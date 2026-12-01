"""Slice 3 asynchronous worker runner: heartbeat, due scheduler, SKIP LOCKED claim, and execution."""

from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import time
from types import FrameType

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.base import utcnow
from app.db.models import WorkerHeartbeat
from app.db.session import get_session_factory
from app.worker.executor import execute_job
from app.worker.queue import claim_next_job
from app.worker.scheduler import enqueue_due_schedules

logger = logging.getLogger(__name__)


def record_heartbeat(session: Session, worker_id: str) -> WorkerHeartbeat:
    """Upsert a worker heartbeat timestamp in worker_heartbeats."""
    now = utcnow()
    hostname = socket.gethostname()
    metadata = {"pid": os.getpid(), "slice": 3, "mode": "queue_worker"}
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

    session_factory = get_session_factory()
    poll_interval = max(int(settings.worker_poll_interval_seconds), 1)
    heartbeat_interval = max(int(settings.worker_heartbeat_interval_seconds), 1)
    lease_seconds = max(int(settings.worker_lease_seconds), 10)
    last_heartbeat_mono = 0.0

    logger.info(
        "DataOps Hub worker started (Slice 3 SKIP LOCKED mode)",
        extra={
            "worker_id": worker_id,
            "poll_interval_seconds": poll_interval,
            "lease_seconds": lease_seconds,
        },
    )

    while not stop_event.is_set():
        now_mono = time.monotonic()
        if now_mono - last_heartbeat_mono >= heartbeat_interval:
            try:
                with session_factory() as session:
                    record_heartbeat(session, worker_id)
                    session.commit()
                last_heartbeat_mono = now_mono
            except Exception:
                logger.exception("Failed to persist worker heartbeat", extra={"worker_id": worker_id})

        processed_job = False
        try:
            with session_factory() as session:
                processed_job = run_worker_tick(session, worker_id, lease_seconds=lease_seconds)
        except Exception:
            logger.exception("Worker loop iteration failed", extra={"worker_id": worker_id})

        if not processed_job:
            stop_event.wait(timeout=poll_interval)

    logger.info("DataOps Hub worker stopped gracefully", extra={"worker_id": worker_id})


if __name__ == "__main__":
    run_worker()
