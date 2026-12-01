"""Deterministic interval/cron schedule validation, next_run_at calculation, and due-job enqueueing."""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, timedelta

from croniter import croniter  # type: ignore[import-untyped]
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.base import utcnow
from app.db.models import JobQueue, Pipeline, PipelineRun

logger = logging.getLogger(__name__)

VALID_SCHEDULE_TYPES = frozenset({"manual", "interval", "cron"})
_INTERVAL_RE = re.compile(r"^\s*([1-9][0-9]*)\s*([smhd])\s*$", re.IGNORECASE)
_INTERVAL_MULTIPLIERS: dict[str, int] = {
    "s": 1,
    "m": 60,
    "h": 3600,
    "d": 86400,
}


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def parse_interval_seconds(schedule_expr: str) -> int:
    """Parse an interval expression like '30s', '15m', '2h', or '1d' into positive seconds."""
    if not isinstance(schedule_expr, str):
        raise ValueError("Expressão de intervalo inválida.")
    match = _INTERVAL_RE.match(schedule_expr)
    if not match:
        raise ValueError(
            f"Expressão de intervalo inválida '{schedule_expr}'. "
            "Use formato positivo como '30s', '15m', '1h' ou '1d'."
        )
    amount = int(match.group(1))
    unit = match.group(2).lower()
    seconds = amount * _INTERVAL_MULTIPLIERS[unit]
    if seconds <= 0:
        raise ValueError("Intervalo de agendamento deve ser estritamente positivo.")
    return seconds


def validate_schedule(schedule_type: str, schedule_expr: str | None) -> tuple[str, str | None]:
    """Validate and normalize (schedule_type, schedule_expr) for manual, interval, or 5-field cron."""
    normalized_type = (schedule_type or "").strip().lower()
    if normalized_type not in VALID_SCHEDULE_TYPES:
        raise ValueError(
            f"Tipo de agendamento inválido '{schedule_type}'. Valores permitidos: manual, interval, cron."
        )

    cleaned_expr = schedule_expr.strip() if isinstance(schedule_expr, str) and schedule_expr.strip() else None

    if normalized_type == "manual":
        if cleaned_expr is not None:
            raise ValueError("Pipelines com schedule_type='manual' não devem definir schedule_expr.")
        return "manual", None

    if cleaned_expr is None:
        raise ValueError(f"schedule_expr é obrigatório para schedule_type='{normalized_type}'.")

    if normalized_type == "interval":
        parse_interval_seconds(cleaned_expr)
        return "interval", cleaned_expr

    # 5-field standard cron expression
    fields = cleaned_expr.split()
    if len(fields) != 5:
        raise ValueError(
            f"Expressão cron inválida '{cleaned_expr}'. Informe exatamente 5 campos (ex.: '*/15 * * * *')."
        )
    if not croniter.is_valid(cleaned_expr):
        raise ValueError(f"Expressão cron inválida '{cleaned_expr}'.")
    try:
        croniter(cleaned_expr, datetime.now(UTC)).get_next(datetime)
    except Exception as exc:
        raise ValueError(f"Expressão cron inválida '{cleaned_expr}': {exc}") from exc

    return "cron", cleaned_expr


def compute_next_run_at(
    schedule_type: str,
    schedule_expr: str | None,
    *,
    base_time: datetime | None = None,
) -> datetime | None:
    """Calculate the next UTC execution timestamp for a validated schedule configuration."""
    normalized_type, cleaned_expr = validate_schedule(schedule_type, schedule_expr)
    if normalized_type == "manual" or cleaned_expr is None:
        return None

    base = _ensure_utc(base_time or utcnow())
    if normalized_type == "interval":
        delta = timedelta(seconds=parse_interval_seconds(cleaned_expr))
        return base + delta

    next_dt: datetime = croniter(cleaned_expr, base).get_next(datetime)
    return _ensure_utc(next_dt)


def _build_schedule_idempotency_key(pipeline: Pipeline, slot_time: datetime) -> str:
    slot_utc = _ensure_utc(slot_time)
    return f"schedule:{pipeline.id}:{slot_utc.strftime('%Y%m%dT%H%M%SZ')}"


def enqueue_due_schedules(session: Session, *, now: datetime | None = None) -> int:
    """Enqueue due active interval/cron pipelines with deterministic slot idempotency keys.

    Locks due pipeline rows with ``FOR UPDATE SKIP LOCKED`` on PostgreSQL to prevent concurrent
    workers from double-enqueueing the same scheduled slot, and advances ``next_run_at`` past ``now``.
    """
    current_time = _ensure_utc(now or utcnow())
    stmt = (
        select(Pipeline)
        .where(
            Pipeline.is_active.is_(True),
            Pipeline.schedule_type.in_(["interval", "cron"]),
            Pipeline.next_run_at.is_not(None),
            Pipeline.next_run_at <= current_time,
        )
        .order_by(Pipeline.next_run_at.asc())
    )

    bind = session.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)

    due_pipelines = list(session.scalars(stmt).all())
    enqueued = 0

    for pipeline in due_pipelines:
        if pipeline.next_run_at is None:
            continue

        slot_time = _ensure_utc(pipeline.next_run_at)
        idem_key = _build_schedule_idempotency_key(pipeline, slot_time)

        existing_run = session.scalar(select(PipelineRun).where(PipelineRun.idempotency_key == idem_key))
        if existing_run is None:
            run = PipelineRun(
                pipeline_id=pipeline.id,
                idempotency_key=idem_key,
                status="PENDING",
                trigger_type="schedule",
                attempt=1,
                started_at=current_time,
                created_at=current_time,
            )
            session.add(run)
            session.flush()

            job = JobQueue(
                pipeline_run_id=run.id,
                job_type="pipeline_run",
                status="QUEUED",
                priority=0,
                payload_json={
                    "pipeline_id": str(pipeline.id),
                    "run_id": str(run.id),
                    "scheduled_slot": slot_time.isoformat(),
                },
                attempts=0,
                max_attempts=3,
                available_at=current_time,
                created_at=current_time,
                updated_at=current_time,
            )
            session.add(job)
            enqueued += 1
            logger.info(
                "Enqueued scheduled pipeline run",
                extra={
                    "pipeline_id": str(pipeline.id),
                    "run_id": str(run.id),
                    "schedule_type": pipeline.schedule_type,
                    "slot": slot_time.isoformat(),
                },
            )

        try:
            pipeline.next_run_at = compute_next_run_at(
                pipeline.schedule_type,
                pipeline.schedule_expr,
                base_time=current_time,
            )
        except ValueError:
            logger.exception(
                "Invalid schedule expression on active pipeline; clearing next_run_at",
                extra={"pipeline_id": str(pipeline.id), "schedule_expr": pipeline.schedule_expr},
            )
            pipeline.next_run_at = None

    session.flush()
    return enqueued
