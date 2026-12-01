"""SQL analytics queries powering the DataOps Hub Overview dashboard."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.db.models import Incident, PipelineRun
from app.schemas.analytics import OverviewMetricsResponse


def _normalize_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def get_overview_metrics(
    session: Session,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
) -> OverviewMetricsResponse:
    """Compute overview KPIs directly in SQL with optional from/to date filters."""
    from_utc = _normalize_utc(date_from)
    to_utc = _normalize_utc(date_to)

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
        func.coalesce(func.sum(PipelineRun.rows_processed), 0).label("total_rows_processed"),
        func.coalesce(func.sum(PipelineRun.rows_quarantined), 0).label("total_rows_quarantined"),
    )

    if from_utc is not None:
        run_stmt = run_stmt.where(PipelineRun.started_at >= from_utc)
    if to_utc is not None:
        run_stmt = run_stmt.where(PipelineRun.started_at <= to_utc)

    row = session.execute(run_stmt).one()

    total_runs = int(row.total_runs or 0)
    success_count = int(row.success_count or 0)
    partial_success_count = int(row.partial_success_count or 0)
    failed_count = int(row.failed_count or 0)
    avg_duration_ms = round(float(row.avg_duration_ms or 0.0), 2) if total_runs > 0 else 0.0
    total_rows_processed = int(row.total_rows_processed or 0)
    total_rows_quarantined = int(row.total_rows_quarantined or 0)
    success_rate = round((success_count / total_runs) * 100.0, 2) if total_runs > 0 else 0.0

    incident_stmt = select(func.count(Incident.id)).where(Incident.status == "open")
    if from_utc is not None:
        incident_stmt = incident_stmt.where(Incident.opened_at >= from_utc)
    if to_utc is not None:
        incident_stmt = incident_stmt.where(Incident.opened_at <= to_utc)
    open_incidents = int(session.scalar(incident_stmt) or 0)

    return OverviewMetricsResponse(
        total_runs=total_runs,
        success_count=success_count,
        partial_success_count=partial_success_count,
        failed_count=failed_count,
        success_rate=success_rate,
        avg_duration_ms=avg_duration_ms,
        total_rows_processed=total_rows_processed,
        total_rows_quarantined=total_rows_quarantined,
        open_incidents=open_incidents,
    )
