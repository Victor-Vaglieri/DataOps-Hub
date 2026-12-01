"""Slice 1 worker skeleton: publishes periodic liveness heartbeats to PostgreSQL.

Full job queue consumption (FOR UPDATE SKIP LOCKED) and Pandas + Pandera pipeline
execution are scheduled for Slice 3.
"""

from __future__ import annotations

import logging
import os
import signal
import socket
import threading
from types import FrameType

from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.base import utcnow
from app.db.models import WorkerHeartbeat
from app.db.session import get_session_factory

logger = logging.getLogger(__name__)


def record_heartbeat(session: Session, worker_id: str) -> WorkerHeartbeat:
    """Upsert a worker heartbeat timestamp in worker_heartbeats."""
    now = utcnow()
    hostname = socket.gethostname()
    heartbeat = session.get(WorkerHeartbeat, worker_id)
    if heartbeat is None:
        heartbeat = WorkerHeartbeat(
            worker_id=worker_id,
            hostname=hostname,
            status="alive",
            last_seen_at=now,
            metadata_json={"pid": os.getpid(), "slice": 1, "mode": "heartbeat_only"},
        )
        session.add(heartbeat)
    else:
        heartbeat.hostname = hostname
        heartbeat.status = "alive"
        heartbeat.last_seen_at = now
        heartbeat.metadata_json = {"pid": os.getpid(), "slice": 1, "mode": "heartbeat_only"}
    session.flush()
    return heartbeat


def run_worker() -> None:
    """Run the heartbeat loop until SIGINT or SIGTERM is received."""
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)

    worker_id = f"worker-{socket.gethostname()}-{os.getpid()}"
    stop_event = threading.Event()

    def _handle_shutdown(signum: int, _frame: FrameType | None) -> None:
        logger.info("Worker received shutdown signal", extra={"signal": signum})
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_shutdown)
    signal.signal(signal.SIGTERM, _handle_shutdown)

    session_factory = get_session_factory()
    logger.info(
        "DataOps Hub worker started (Slice 1 heartbeat mode)",
        extra={"worker_id": worker_id, "interval_seconds": settings.worker_poll_interval_seconds},
    )

    while not stop_event.is_set():
        try:
            with session_factory() as session:
                record_heartbeat(session, worker_id)
                session.commit()
        except Exception:
            logger.exception("Failed to persist worker heartbeat", extra={"worker_id": worker_id})
        stop_event.wait(timeout=settings.worker_poll_interval_seconds)

    logger.info("DataOps Hub worker stopped gracefully", extra={"worker_id": worker_id})


if __name__ == "__main__":
    run_worker()
