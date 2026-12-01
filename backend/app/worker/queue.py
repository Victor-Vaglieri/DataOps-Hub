"""PostgreSQL FOR UPDATE SKIP LOCKED job queue operations with stale-lease recovery and backoff."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.db.base import utcnow
from app.db.models import JobQueue, PipelineRun

logger = logging.getLogger(__name__)

_MAX_ERROR_SUMMARY_LEN = 2000


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def claim_next_job(
    session: Session,
    worker_id: str,
    lease_seconds: int = 60,
) -> JobQueue | None:
    """Atomically claim one eligible job using PostgreSQL ``FOR UPDATE SKIP LOCKED``.

    Eligible jobs:
    - ``status == 'QUEUED'`` and ``available_at <= now``
    - ``status == 'LEASED'`` and ``leased_until < now`` (stale lease recovery after worker crash)

    Ordering: ``priority DESC, available_at ASC, created_at ASC``.
    """
    if lease_seconds < 1:
        raise ValueError("lease_seconds must be >= 1.")

    now = utcnow()
    eligibility = or_(
        and_(JobQueue.status == "QUEUED", JobQueue.available_at <= now),
        and_(
            JobQueue.status == "LEASED",
            JobQueue.leased_until.is_not(None),
            JobQueue.leased_until < now,
        ),
    )

    stmt = (
        select(JobQueue)
        .where(eligibility)
        .order_by(JobQueue.priority.desc(), JobQueue.available_at.asc(), JobQueue.created_at.asc())
        .limit(1)
    )

    bind = session.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)

    job = session.scalar(stmt)
    if job is None:
        return None

    was_stale = job.status == "LEASED"
    previous_owner = job.leased_by

    job.status = "LEASED"
    job.leased_by = worker_id
    job.leased_until = now + timedelta(seconds=lease_seconds)
    job.locked_by = worker_id
    job.locked_at = now
    job.attempts = int(job.attempts or 0) + 1
    job.updated_at = now
    session.flush()

    logger.info(
        "Claimed job from queue",
        extra={
            "job_id": str(job.id),
            "pipeline_run_id": str(job.pipeline_run_id),
            "worker_id": worker_id,
            "attempt": job.attempts,
            "recovered_stale_lease": was_stale,
            "previous_owner": previous_owner if was_stale else None,
        },
    )
    return job


def complete_job(session: Session, job: JobQueue) -> JobQueue:
    """Mark a leased job as COMPLETED and clear lease metadata."""
    now = utcnow()
    job.status = "COMPLETED"
    job.leased_by = None
    job.leased_until = None
    job.locked_by = None
    job.locked_at = None
    job.last_error = None
    job.updated_at = now
    session.flush()
    return job


def fail_or_retry_job(
    session: Session,
    job: JobQueue,
    error_message: str,
    *,
    permanent: bool = False,
    base_backoff_seconds: int = 5,
    max_backoff_seconds: int = 300,
) -> JobQueue:
    """Re-queue a transient job with exponential backoff, or transition to DEAD + FAILED."""
    now = utcnow()
    summary = (error_message or "Unknown worker error").strip()[:_MAX_ERROR_SUMMARY_LEN]

    job.last_error = summary
    job.leased_by = None
    job.leased_until = None
    job.locked_by = None
    job.locked_at = None
    job.updated_at = now

    run = session.get(PipelineRun, job.pipeline_run_id)
    attempts = int(job.attempts or 0)
    max_attempts = max(int(job.max_attempts or 1), 1)

    if permanent or attempts >= max_attempts:
        job.status = "DEAD"
        if run is not None:
            run.status = "FAILED"
            run.finished_at = now
            run.error_summary = summary
            if run.started_at is not None:
                run.duration_ms = max(int((now - _ensure_utc(run.started_at)).total_seconds() * 1000), 0)
        logger.warning(
            "Marked job DEAD and pipeline run FAILED",
            extra={
                "job_id": str(job.id),
                "pipeline_run_id": str(job.pipeline_run_id),
                "attempts": attempts,
                "max_attempts": max_attempts,
                "permanent": permanent,
            },
        )
    else:
        delay_seconds = min(base_backoff_seconds * (2 ** max(attempts - 1, 0)), max_backoff_seconds)
        job.status = "QUEUED"
        job.available_at = now + timedelta(seconds=delay_seconds)
        if run is not None:
            run.status = "PENDING"
            run.error_summary = summary
        logger.warning(
            "Re-queued job with exponential backoff",
            extra={
                "job_id": str(job.id),
                "pipeline_run_id": str(job.pipeline_run_id),
                "attempts": attempts,
                "max_attempts": max_attempts,
                "backoff_seconds": delay_seconds,
            },
        )

    session.flush()
    return job
