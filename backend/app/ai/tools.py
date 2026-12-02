"""Fixed allowlist of 6 read-only operational AI tools executed under DB read-only guards."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.ai.sanitizer import sanitize_for_llm
from app.db.models import Incident, Pipeline, PipelineRun, QualityReport, QuarantineRecord, RunLog
from app.services.analytics_service import get_timeseries_metrics

MAX_RUNS_LIMIT = 25
MAX_LOGS_LIMIT = 100
MAX_INCIDENTS_LIMIT = 25
MIN_METRICS_DAYS = 1
MAX_METRICS_DAYS = 90


def _parse_optional_uuid(raw: str | None) -> tuple[bool, uuid.UUID | None]:
    if raw is None or str(raw).strip() == "":
        return True, None
    try:
        return True, uuid.UUID(str(raw).strip())
    except ValueError:
        return False, None


def _parse_optional_datetime(raw: str | datetime | None) -> datetime | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.replace(tzinfo=UTC) if raw.tzinfo is None else raw.astimezone(UTC)
    text_val = str(raw).strip()
    if not text_val:
        return None
    if text_val.endswith("Z"):
        text_val = text_val[:-1] + "+00:00"
    dt = datetime.fromisoformat(text_val)
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _clamp_int(raw: Any, *, default: int, minimum: int, maximum: int) -> int:
    if raw is None:
        return default
    try:
        parsed = int(raw)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(parsed, maximum))


def list_runs(
    session: Session,
    pipeline_id: str | None = None,
    status: str | None = None,
    date_from: str | datetime | None = None,
    date_to: str | datetime | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """List recent pipeline executions with optional filters (hard cap: limit <= 25)."""
    effective_limit = _clamp_int(limit, default=10, minimum=1, maximum=MAX_RUNS_LIMIT)
    valid_pipe, parsed_pipe_id = _parse_optional_uuid(pipeline_id)
    if not valid_pipe:
        return {"items": [], "total": 0, "limit": effective_limit}

    from_dt = _parse_optional_datetime(date_from)
    to_dt = _parse_optional_datetime(date_to)

    stmt = (
        select(
            PipelineRun,
            Pipeline.name,
            QualityReport.quality_score,
            QualityReport.schema_drift_detected,
        )
        .outerjoin(Pipeline, PipelineRun.pipeline_id == Pipeline.id)
        .outerjoin(QualityReport, QualityReport.pipeline_run_id == PipelineRun.id)
        .order_by(PipelineRun.started_at.desc(), PipelineRun.created_at.desc())
    )
    if parsed_pipe_id is not None:
        stmt = stmt.where(PipelineRun.pipeline_id == parsed_pipe_id)
    if status and str(status).strip():
        stmt = stmt.where(PipelineRun.status == str(status).strip().upper())
    if from_dt is not None:
        stmt = stmt.where(PipelineRun.started_at >= from_dt)
    if to_dt is not None:
        stmt = stmt.where(PipelineRun.started_at <= to_dt)

    rows = session.execute(stmt.limit(effective_limit)).all()
    items = [
        {
            "id": str(run.id),
            "run_id": str(run.id),
            "pipeline_id": str(run.pipeline_id),
            "pipeline_name": pipeline_name,
            "status": run.status,
            "trigger_type": run.trigger_type,
            "attempt": int(run.attempt or 1),
            "started_at": run.started_at.isoformat() if run.started_at else None,
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            "duration_ms": int(run.duration_ms or 0),
            "rows_extracted": int(run.rows_extracted or 0),
            "rows_processed": int(run.rows_processed or 0),
            "rows_loaded": int(run.rows_loaded or 0),
            "rows_quarantined": int(run.rows_quarantined or 0),
            "quality_score": float(quality_score) if quality_score is not None else None,
            "schema_drift_detected": bool(drift_detected) if drift_detected is not None else False,
            "error_summary": run.error_summary,
        }
        for run, pipeline_name, quality_score, drift_detected in rows
    ]
    return dict(sanitize_for_llm({"items": items, "total": len(items), "limit": effective_limit}))


def get_run_details(session: Session, run_id: str) -> dict[str, Any]:
    """Fetch operational details, quality summary pointer, and linked incidents for one run."""
    valid, parsed_run_id = _parse_optional_uuid(run_id)
    if not valid or parsed_run_id is None:
        return {"found": False, "run_id": str(run_id), "error": "Invalid or unknown run_id."}

    row = session.execute(
        select(PipelineRun, Pipeline.name, QualityReport.quality_score, QualityReport.schema_drift_detected)
        .outerjoin(Pipeline, PipelineRun.pipeline_id == Pipeline.id)
        .outerjoin(QualityReport, QualityReport.pipeline_run_id == PipelineRun.id)
        .where(PipelineRun.id == parsed_run_id)
    ).first()
    if row is None:
        return {"found": False, "run_id": str(parsed_run_id), "error": "Run not found."}

    run, pipeline_name, quality_score, drift_detected = row
    linked_incidents = list(
        session.scalars(
            select(Incident)
            .where(Incident.pipeline_run_id == run.id)
            .order_by(Incident.opened_at.desc())
            .limit(10)
        ).all()
    )
    payload: dict[str, Any] = {
        "found": True,
        "id": str(run.id),
        "run_id": str(run.id),
        "pipeline_id": str(run.pipeline_id),
        "pipeline_name": pipeline_name,
        "status": run.status,
        "trigger_type": run.trigger_type,
        "attempt": int(run.attempt or 1),
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "duration_ms": int(run.duration_ms or 0),
        "rows_extracted": int(run.rows_extracted or 0),
        "rows_processed": int(run.rows_processed or 0),
        "rows_loaded": int(run.rows_loaded or 0),
        "rows_quarantined": int(run.rows_quarantined or 0),
        "quality_score": float(quality_score) if quality_score is not None else None,
        "schema_drift_detected": bool(drift_detected) if drift_detected is not None else False,
        "error_summary": run.error_summary,
        "incidents": [
            {
                "id": str(inc.id),
                "category": inc.category,
                "severity": inc.severity,
                "status": inc.status,
                "title": inc.title,
                "description": inc.description,
                "root_cause": inc.root_cause,
            }
            for inc in linked_incidents
        ],
    }
    return dict(sanitize_for_llm(payload))


def get_quality_report(session: Session, run_id: str) -> dict[str, Any]:
    """Return quality report counters, schema drift, and structural quarantine aggregations (NO raw rows)."""
    valid, parsed_run_id = _parse_optional_uuid(run_id)
    if not valid or parsed_run_id is None:
        return {"found": False, "run_id": str(run_id), "error": "Invalid or unknown run_id."}

    report = session.scalar(select(QualityReport).where(QualityReport.pipeline_run_id == parsed_run_id))
    if report is None:
        return {"found": False, "run_id": str(parsed_run_id), "error": "Quality report not found."}

    # Strictly aggregate structural columns ONLY — never SELECT raw_payload_json / raw_snapshot!
    quarantine_rows = session.execute(
        select(
            QuarantineRecord.column_name,
            QuarantineRecord.rule_type,
            QuarantineRecord.error_message,
            func.count(QuarantineRecord.id).label("violation_count"),
        )
        .where(QuarantineRecord.pipeline_run_id == parsed_run_id)
        .group_by(
            QuarantineRecord.column_name,
            QuarantineRecord.rule_type,
            QuarantineRecord.error_message,
        )
        .order_by(func.count(QuarantineRecord.id).desc())
        .limit(50)
    ).all()

    quarantine_summary = [
        {
            "column_name": col_name,
            "rule_type": str(rule_type),
            "reason": str(error_message),
            "count": int(violation_count or 0),
        }
        for col_name, rule_type, error_message, violation_count in quarantine_rows
    ]

    payload: dict[str, Any] = {
        "found": True,
        "pipeline_run_id": str(report.pipeline_run_id),
        "total_rows": int(report.total_rows or 0),
        "valid_rows": int(report.valid_rows or 0),
        "invalid_rows": int(report.invalid_rows or 0),
        "duplicate_rows": int(report.duplicate_rows or 0),
        "null_violations": int(report.null_violations or 0),
        "type_violations": int(report.type_violations or 0),
        "consistency_violations": int(report.consistency_violations or 0),
        "quality_score": float(report.quality_score or 0.0),
        "schema_drift_detected": bool(report.schema_drift_detected),
        "schema_drift_details": dict(report.schema_drift_details or {}),
        "rule_results_json": dict(report.rule_results_json or {}),
        "quarantine_summary": quarantine_summary,
    }
    return dict(sanitize_for_llm(payload))


def get_run_logs(
    session: Session,
    run_id: str,
    level: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Fetch sanitized structured execution logs for a run (hard cap: limit <= 100)."""
    effective_limit = _clamp_int(limit, default=50, minimum=1, maximum=MAX_LOGS_LIMIT)
    valid, parsed_run_id = _parse_optional_uuid(run_id)
    if not valid or parsed_run_id is None:
        return {"run_id": str(run_id), "items": [], "total": 0, "limit": effective_limit}

    stmt = select(RunLog).where(RunLog.pipeline_run_id == parsed_run_id)
    if level and str(level).strip():
        stmt = stmt.where(RunLog.level == str(level).strip().upper())

    entries = list(session.scalars(stmt.order_by(RunLog.logged_at.desc()).limit(effective_limit)).all())
    items = [
        {
            "id": str(entry.id),
            "level": entry.level,
            "stage": entry.stage,
            "message": entry.message,
            "context_json": dict(entry.context_json or {}),
            "logged_at": entry.logged_at.isoformat() if entry.logged_at else None,
        }
        for entry in entries
    ]
    return dict(
        sanitize_for_llm(
            {
                "run_id": str(parsed_run_id),
                "items": items,
                "total": len(items),
                "limit": effective_limit,
            }
        )
    )


def list_incidents(
    session: Session,
    status: str | None = None,
    severity: str | None = None,
    pipeline_id: str | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """List operational incidents filtered by status/severity/pipeline (hard cap: limit <= 25)."""
    effective_limit = _clamp_int(limit, default=10, minimum=1, maximum=MAX_INCIDENTS_LIMIT)
    valid_pipe, parsed_pipe_id = _parse_optional_uuid(pipeline_id)
    if not valid_pipe:
        return {"items": [], "total": 0, "limit": effective_limit}

    stmt = (
        select(Incident, Pipeline.name)
        .outerjoin(Pipeline, Incident.pipeline_id == Pipeline.id)
        .order_by(Incident.opened_at.desc(), Incident.created_at.desc())
    )
    if status and str(status).strip():
        stmt = stmt.where(Incident.status == str(status).strip().lower())
    if severity and str(severity).strip():
        stmt = stmt.where(Incident.severity == str(severity).strip().lower())
    if parsed_pipe_id is not None:
        stmt = stmt.where(Incident.pipeline_id == parsed_pipe_id)

    rows = session.execute(stmt.limit(effective_limit)).all()
    items = [
        {
            "id": str(inc.id),
            "pipeline_id": str(inc.pipeline_id),
            "pipeline_name": pipeline_name,
            "pipeline_run_id": str(inc.pipeline_run_id) if inc.pipeline_run_id else None,
            "category": inc.category,
            "title": inc.title,
            "description": inc.description,
            "severity": inc.severity,
            "status": inc.status,
            "root_cause": inc.root_cause,
            "opened_at": inc.opened_at.isoformat() if inc.opened_at else None,
            "resolved_at": inc.resolved_at.isoformat() if inc.resolved_at else None,
        }
        for inc, pipeline_name in rows
    ]
    return dict(sanitize_for_llm({"items": items, "total": len(items), "limit": effective_limit}))


def get_pipeline_metrics(
    session: Session,
    pipeline_id: str | None = None,
    days: int = 7,
) -> dict[str, Any]:
    """Compute operational KPIs and daily trend over a bounded period (1 <= days <= 90)."""
    effective_days = _clamp_int(days, default=7, minimum=MIN_METRICS_DAYS, maximum=MAX_METRICS_DAYS)
    valid_pipe, parsed_pipe_id = _parse_optional_uuid(pipeline_id)
    if not valid_pipe:
        return {
            "days": effective_days,
            "pipeline_id": pipeline_id,
            "total_runs": 0,
            "success_count": 0,
            "partial_success_count": 0,
            "failed_count": 0,
            "success_rate": 0.0,
            "avg_duration_ms": 0.0,
            "total_rows_loaded": 0,
            "total_rows_quarantined": 0,
            "open_incidents": 0,
            "daily_trend": [],
        }

    now = datetime.now(UTC)
    since = now - timedelta(days=effective_days)

    run_stmt = select(
        func.count(PipelineRun.id).label("total_runs"),
        func.coalesce(func.sum(case((PipelineRun.status == "SUCCESS", 1), else_=0)), 0).label(
            "success_count"
        ),
        func.coalesce(func.sum(case((PipelineRun.status == "PARTIAL_SUCCESS", 1), else_=0)), 0).label(
            "partial_success_count"
        ),
        func.coalesce(func.sum(case((PipelineRun.status == "FAILED", 1), else_=0)), 0).label("failed_count"),
        func.coalesce(func.avg(PipelineRun.duration_ms), 0.0).label("avg_duration_ms"),
        func.coalesce(func.sum(PipelineRun.rows_loaded), 0).label("total_rows_loaded"),
        func.coalesce(func.sum(PipelineRun.rows_quarantined), 0).label("total_rows_quarantined"),
    ).where(PipelineRun.started_at >= since)

    if parsed_pipe_id is not None:
        run_stmt = run_stmt.where(PipelineRun.pipeline_id == parsed_pipe_id)

    agg = session.execute(run_stmt).one()
    total_runs = int(agg.total_runs or 0)
    success_count = int(agg.success_count or 0)
    partial_count = int(agg.partial_success_count or 0)
    failed_count = int(agg.failed_count or 0)
    success_rate = round((success_count / total_runs) * 100.0, 2) if total_runs > 0 else 0.0
    avg_duration_ms = round(float(agg.avg_duration_ms or 0.0), 2) if total_runs > 0 else 0.0

    inc_stmt = select(func.count(Incident.id)).where(Incident.status == "open")
    if parsed_pipe_id is not None:
        inc_stmt = inc_stmt.where(Incident.pipeline_id == parsed_pipe_id)
    open_incidents = int(session.scalar(inc_stmt) or 0)

    timeseries = get_timeseries_metrics(
        session,
        bucket="day",
        date_from=since,
        pipeline_id=str(parsed_pipe_id) if parsed_pipe_id else None,
    )
    trend_points = [pt.model_dump() for pt in timeseries.items[-14:]]

    payload: dict[str, Any] = {
        "days": effective_days,
        "pipeline_id": str(parsed_pipe_id) if parsed_pipe_id else None,
        "total_runs": total_runs,
        "success_count": success_count,
        "partial_success_count": partial_count,
        "failed_count": failed_count,
        "success_rate": success_rate,
        "avg_duration_ms": avg_duration_ms,
        "total_rows_loaded": int(agg.total_rows_loaded or 0),
        "total_rows_quarantined": int(agg.total_rows_quarantined or 0),
        "open_incidents": open_incidents,
        "daily_trend": trend_points,
    }
    return dict(sanitize_for_llm(payload))


TOOL_REGISTRY: dict[str, Callable[..., Any]] = {
    "list_runs": list_runs,
    "get_run_details": get_run_details,
    "get_quality_report": get_quality_report,
    "get_run_logs": get_run_logs,
    "list_incidents": list_incidents,
    "get_pipeline_metrics": get_pipeline_metrics,
}

ALLOWED_TOOLS: frozenset[str] = frozenset(TOOL_REGISTRY.keys())


def execute_read_only_tool(
    session: Session,
    name: str,
    args: dict[str, Any] | None = None,
) -> Any:
    """Execute one allowlisted read-only tool inside a DB-enforced read-only context."""
    tool_name = str(name or "").strip()
    if tool_name not in TOOL_REGISTRY:
        raise ValueError(f"Tool '{tool_name}' is not permitted by the read-only allowlist.")

    if args is None:
        tool_args: dict[str, Any] = {}
    elif isinstance(args, dict):
        tool_args = dict(args)
    else:
        raise ValueError("Tool arguments must be a JSON object.")

    handler = TOOL_REGISTRY[tool_name]
    bind = session.get_bind()
    dialect_name = bind.dialect.name if bind is not None else "sqlite"

    if dialect_name == "postgresql" and bind is not None:
        # Open an isolated read-only PostgreSQL transaction so SET TRANSACTION READ ONLY
        # works cleanly even when the caller session already ran SELECT statements.
        engine = bind.engine if isinstance(bind, sa.Connection) else bind
        with engine.connect() as ro_conn:
            ro_conn.execute(sa.text("SET TRANSACTION READ ONLY"))
            ro_session = Session(bind=ro_conn, autoflush=False, future=True)
            try:
                raw_result = handler(ro_session, **tool_args)
            finally:
                ro_session.close()
                ro_conn.rollback()
    else:
        # SQLite: enforce DB-level PRAGMA query_only = ON and ALWAYS restore OFF in finally
        # so the caller session can still persist AiAuditLog rows afterward.
        session.execute(sa.text("PRAGMA query_only = ON"))
        try:
            raw_result = handler(session, **tool_args)
        finally:
            try:
                session.execute(sa.text("PRAGMA query_only = OFF"))
            except Exception:
                session.rollback()
                session.execute(sa.text("PRAGMA query_only = OFF"))

    return sanitize_for_llm(raw_result)
