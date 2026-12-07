"""Slice 3 asynchronous worker runner: heartbeat, due scheduler, SKIP LOCKED claim, and execution."""

from __future__ import annotations

import logging
import os
import re
import signal
import socket
import threading
import time
from types import FrameType

from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, redact_sensitive
from app.db.base import utcnow
from app.db.models import WorkerHeartbeat
from app.db.session import get_session_factory
from app.worker.executor import execute_job
from app.worker.queue import claim_next_job
from app.worker.scheduler import enqueue_due_schedules

logger = logging.getLogger(__name__)

_URL_CREDENTIALS_PATTERN = re.compile(r"(://)([^/\s@:]+):([^/\s@]+)@")


def _sanitize_worker_error(exc: Exception) -> str:
    """Return a bounded, credential-redacted summary of a transient worker exception."""
    raw = str(exc) or type(exc).__name__
    masked = _URL_CREDENTIALS_PATTERN.sub(r"\1[REDACTED]:[REDACTED]@", raw)
    redacted = str(redact_sensitive(masked))
    return redacted[:280]


def record_heartbeat(
    session: Session,
    worker_id: str,
    *,
    mode: str = "queue_worker",
) -> WorkerHeartbeat:
    """Upsert a worker heartbeat timestamp in worker_heartbeats."""
    now = utcnow()
    hostname = socket.gethostname()
    metadata = {"pid": os.getpid(), "slice": 3, "mode": mode}
    heartbeat = session.get(WorkerHeartbeat, worker_id)
    if heartbeat is None:
        heartbeat = WorkerHeartbeat(
            worker_id=worker_id,
            hostname=hostname,
            status="alive",
            last_seen_at=now,
            metadata_json=metadata,
        )
        session.add(heartbeat)
    else:
        heartbeat.hostname = hostname
        heartbeat.status = "alive"
        heartbeat.last_seen_at = now
        heartbeat.metadata_json = metadata
    session.flush()
    return heartbeat


def run_worker_tick(session: Session, worker_id: str, *, lease_seconds: int = 60) -> bool:
    """Run one scheduler + claim + execute iteration; return True if a job was processed."""
    enqueue_due_schedules(session)
    session.commit()

    claimed = claim_next_job(session, worker_id, lease_seconds=lease_seconds)
    session.commit()
    if claimed is None:
        return False

    execute_job(session, claimed, worker_id)
    session.commit()
    return True


def run_worker_loop(
    *,
    stop_event: threading.Event,
    worker_id: str,
    session_factory: sessionmaker[Session],
    poll_interval_seconds: int,
    heartbeat_interval_seconds: int,
    lease_seconds: int,
    mode: str = "queue_worker",
) -> None:
    """Run heartbeat, due-schedule enqueue, and job execution loop until stop_event is set."""
    poll_interval = max(int(poll_interval_seconds), 1)
    heartbeat_interval = max(int(heartbeat_interval_seconds), 1)
    safe_lease_seconds = max(int(lease_seconds), 10)
    last_heartbeat_mono: float | None = None

    logger.info(
        "DataOps Hub worker started",
        extra={
            "worker_id": worker_id,
            "mode": mode,
            "poll_interval_seconds": poll_interval,
            "heartbeat_interval_seconds": heartbeat_interval,
            "lease_seconds": safe_lease_seconds,
        },
    )

    while not stop_event.is_set():
        now_mono = time.monotonic()
        if last_heartbeat_mono is None or (now_mono - last_heartbeat_mono >= heartbeat_interval):
            try:
                with session_factory() as session:
                    record_heartbeat(session, worker_id, mode=mode)
                    session.commit()
                last_heartbeat_mono = now_mono
            except Exception as exc:
                logger.warning(
                    "Failed to persist worker heartbeat",
                    extra={
                        "worker_id": worker_id,
                        "mode": mode,
                        "error_type": type(exc).__name__,
                        "error": _sanitize_worker_error(exc),
                    },
                )

        if stop_event.is_set():
            break

        processed_job = False
        try:
            with session_factory() as session:
                processed_job = run_worker_tick(session, worker_id, lease_seconds=safe_lease_seconds)
        except Exception as exc:
            logger.warning(
                "Worker loop iteration failed",
                extra={
                    "worker_id": worker_id,
                    "mode": mode,
                    "error_type": type(exc).__name__,
                    "error": _sanitize_worker_error(exc),
                },
            )

        if not processed_job:
            stop_event.wait(timeout=poll_interval)

    logger.info(
        "DataOps Hub worker stopped gracefully",
        extra={"worker_id": worker_id, "mode": mode},
    )


class EmbeddedWorker:
    """Managed daemon thread wrapper running the worker loop inside FastAPI lifespan."""

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        session_factory: sessionmaker[Session] | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._session_factory = session_factory or get_session_factory()
        self._stop_event = threading.Event()
        self._worker_id = f"embedded-worker-{socket.gethostname()}-{os.getpid()}"
        self._thread: threading.Thread | None = None

    @property
    def is_alive(self) -> bool:
        """Return True when the managed embedded worker thread is running."""
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        """Spawn the daemon worker thread if not already active."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=run_worker_loop,
            kwargs={
                "stop_event": self._stop_event,
                "worker_id": self._worker_id,
                "session_factory": self._session_factory,
                "poll_interval_seconds": self._settings.worker_poll_interval_seconds,
                "heartbeat_interval_seconds": self._settings.worker_heartbeat_interval_seconds,
                "lease_seconds": self._settings.worker_lease_seconds,
                "mode": "embedded_worker",
            },
            name="dataops-embedded-worker",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """Signal immediate shutdown via threading.Event and join the daemon thread."""
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            if self._thread.is_alive():
                logger.warning(
                    "Embedded worker thread did not terminate within shutdown timeout",
                    extra={"worker_id": self._worker_id, "timeout_seconds": timeout},
                )
            self._thread = None


def run_worker() -> None:
    """Run the PostgreSQL SKIP LOCKED worker loop until SIGINT or SIGTERM is received."""
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)

    worker_id = f"worker-{socket.gethostname()}-{os.getpid()}"
    stop_event = threading.Event()

    def _handle_shutdown(signum: int, _frame: FrameType | None) -> None:
        logger.info("Worker received shutdown signal", extra={"signal": signum, "worker_id": worker_id})
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_shutdown)
    signal.signal(signal.SIGTERM, _handle_shutdown)

    run_worker_loop(
        stop_event=stop_event,
        worker_id=worker_id,
        session_factory=get_session_factory(),
        poll_interval_seconds=settings.worker_poll_interval_seconds,
        heartbeat_interval_seconds=settings.worker_heartbeat_interval_seconds,
        lease_seconds=settings.worker_lease_seconds,
        mode="queue_worker",
    )


if __name__ == "__main__":
    run_worker()
