"""SQL analytics queries, dual-dialect time-series aggregations, and safe JSON/CSV report exports."""

from __future__ import annotations

import csv
import io
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.db.models import Incident, Pipeline, PipelineRun, QualityReport
from app.schemas.analytics import (
    OverviewMetricsResponse,
    ReportExportRunItem,
    ReportExportSummary,
    TimeseriesPoint,
    TimeseriesResponse,
)

MAX_EXPORT_ROWS = 5000
_DANGEROUS_CSV_LEADING_CHARS = frozenset({"=", "+", "-", "@", "\t", "\r"})
CSV_EXPORT_HEADERS = (
    "run_id",
    "pipeline_id",
    "pipeline_name",
    "status",
    "trigger_type",
    "started_at",
    "finished_at",
    "duration_ms",
    "rows_extracted",
    "rows_loaded",
    "rows_quarantined",
    "quality_score",
    "schema_drift_detected",
    "error_summary",
)


def _normalize_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_optional_pipeline_uuid(pipeline_id: str | None) -> tuple[bool, uuid.UUID | None]:
    """Return ``(valid, parsed_uuid)`` where valid=False means invalid UUID filter (returns empty)."""
    if not pipeline_id:
        return True, None
    try:
        return True, uuid.UUID(pipeline_id)
    except ValueError:
        return False, None


def sanitize_csv_cell(value: Any) -> str:
    """Neutralize CSV formula injection (OWASP) for cells starting with =, +, -, @, tab, or CR.

    Checks both the first character and the first character after leading ASCII whitespace so
    padded payloads like ``"  =CMD|..."`` or ``"\\t=1+1"`` are also neutralized while preserving
    the original text behind a leading single quote.
    """
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat()
    text = str(value)
    if not text:
        return ""
    stripped = text.lstrip(" \t\r\n")
    if text[0] in _DANGEROUS_CSV_LEADING_CHARS or (stripped and stripped[0] in _DANGEROUS_CSV_LEADING_CHARS):
        return f"'{text}"
    return text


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


def get_timeseries_metrics(
    session: Session,
    *,
    bucket: Literal["day", "hour"] = "day",
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    pipeline_id: str | None = None,
) -> TimeseriesResponse:
    """Compute chronologically ordered SQL time-series buckets (PostgreSQL date_trunc + SQLite strftime)."""
    valid_pipe, parsed_pipeline_id = _parse_optional_pipeline_uuid(pipeline_id)
    if not valid_pipe:
        return TimeseriesResponse(bucket=bucket, items=[], total=0)

    from_utc = _normalize_utc(date_from)
    to_utc = _normalize_utc(date_to)

    bind = session.get_bind()
    dialect_name = bind.dialect.name if bind is not None else "sqlite"

    if dialect_name == "postgresql":
        utc_ts = func.timezone("UTC", PipelineRun.started_at)
        if bucket == "hour":
            bucket_expr = func.to_char(
                func.date_trunc("hour", utc_ts),
                'YYYY-MM-DD"T"HH24:00:00"Z"',
            )
        else:
            bucket_expr = func.to_char(
                func.date_trunc("day", utc_ts),
                "YYYY-MM-DD",
            )
    else:
        fmt = "%Y-%m-%dT%H:00:00Z" if bucket == "hour" else "%Y-%m-%d"
        bucket_expr = func.strftime(fmt, PipelineRun.started_at)

    labeled_bucket = bucket_expr.label("bucket")
    stmt = (
        select(
            labeled_bucket,
            func.count(PipelineRun.id).label("total_runs"),
            func.coalesce(func.sum(case((PipelineRun.status == "SUCCESS", 1), else_=0)), 0).label(
                "success_count"
            ),
            func.coalesce(func.sum(case((PipelineRun.status == "PARTIAL_SUCCESS", 1), else_=0)), 0).label(
                "partial_success_count"
            ),
            func.coalesce(func.sum(case((PipelineRun.status == "FAILED", 1), else_=0)), 0).label(
                "failed_count"
            ),
            func.coalesce(func.avg(PipelineRun.duration_ms), 0.0).label("avg_duration_ms"),
            func.coalesce(func.sum(PipelineRun.rows_loaded), 0).label("rows_loaded"),
            func.coalesce(func.sum(PipelineRun.rows_quarantined), 0).label("rows_quarantined"),
        )
        .group_by(bucket_expr)
        .order_by(bucket_expr.asc())
    )

    if from_utc is not None:
        stmt = stmt.where(PipelineRun.started_at >= from_utc)
    if to_utc is not None:
        stmt = stmt.where(PipelineRun.started_at <= to_utc)
    if parsed_pipeline_id is not None:
        stmt = stmt.where(PipelineRun.pipeline_id == parsed_pipeline_id)

    rows = session.execute(stmt).all()
    points = [
        TimeseriesPoint(
            bucket=str(row.bucket),
            total_runs=int(row.total_runs or 0),
            success_count=int(row.success_count or 0),
            partial_success_count=int(row.partial_success_count or 0),
            failed_count=int(row.failed_count or 0),
            avg_duration_ms=round(float(row.avg_duration_ms or 0.0), 2),
            rows_loaded=int(row.rows_loaded or 0),
            rows_quarantined=int(row.rows_quarantined or 0),
        )
        for row in rows
        if row.bucket is not None
    ]
    return TimeseriesResponse(bucket=bucket, items=points, total=len(points))


def build_export_report_data(
    session: Session,
    *,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    pipeline_id: str | None = None,
    limit: int = MAX_EXPORT_ROWS,
) -> tuple[ReportExportSummary, list[ReportExportRunItem]]:
    """Query bounded filtered runs and SQL summary for JSON/CSV analytical report exports."""
    valid_pipe, parsed_pipeline_id = _parse_optional_pipeline_uuid(pipeline_id)
    if not valid_pipe:
        empty_summary = ReportExportSummary(
            total_runs=0,
            success_count=0,
            partial_success_count=0,
            failed_count=0,
            success_rate=0.0,
            avg_duration_ms=0.0,
            total_rows_extracted=0,
            total_rows_loaded=0,
            total_rows_quarantined=0,
        )
        return empty_summary, []

    from_utc = _normalize_utc(date_from)
    to_utc = _normalize_utc(date_to)
    effective_limit = min(max(int(limit), 1), MAX_EXPORT_ROWS)

    summary_stmt = select(
        func.count(PipelineRun.id).label("total_runs"),
        func.coalesce(func.sum(case((PipelineRun.status == "SUCCESS", 1), else_=0)), 0).label(
            "success_count"
        ),
        func.coalesce(func.sum(case((PipelineRun.status == "PARTIAL_SUCCESS", 1), else_=0)), 0).label(
            "partial_success_count"
        ),
        func.coalesce(func.sum(case((PipelineRun.status == "FAILED", 1), else_=0)), 0).label("failed_count"),
        func.coalesce(func.avg(PipelineRun.duration_ms), 0.0).label("avg_duration_ms"),
        func.coalesce(func.sum(PipelineRun.rows_extracted), 0).label("total_rows_extracted"),
        func.coalesce(func.sum(PipelineRun.rows_loaded), 0).label("total_rows_loaded"),
        func.coalesce(func.sum(PipelineRun.rows_quarantined), 0).label("total_rows_quarantined"),
    )

    runs_stmt = (
        select(
            PipelineRun,
            Pipeline.name,
            QualityReport.quality_score,
            QualityReport.schema_drift_detected,
        )
        .outerjoin(Pipeline, PipelineRun.pipeline_id == Pipeline.id)
        .outerjoin(QualityReport, QualityReport.pipeline_run_id == PipelineRun.id)
    )

    if from_utc is not None:
        summary_stmt = summary_stmt.where(PipelineRun.started_at >= from_utc)
        runs_stmt = runs_stmt.where(PipelineRun.started_at >= from_utc)
    if to_utc is not None:
        summary_stmt = summary_stmt.where(PipelineRun.started_at <= to_utc)
        runs_stmt = runs_stmt.where(PipelineRun.started_at <= to_utc)
    if parsed_pipeline_id is not None:
        summary_stmt = summary_stmt.where(PipelineRun.pipeline_id == parsed_pipeline_id)
        runs_stmt = runs_stmt.where(PipelineRun.pipeline_id == parsed_pipeline_id)

    agg = session.execute(summary_stmt).one()
    total_runs = int(agg.total_runs or 0)
    success_count = int(agg.success_count or 0)
    summary = ReportExportSummary(
        total_runs=total_runs,
        success_count=success_count,
        partial_success_count=int(agg.partial_success_count or 0),
        failed_count=int(agg.failed_count or 0),
        success_rate=round((success_count / total_runs) * 100.0, 2) if total_runs > 0 else 0.0,
        avg_duration_ms=round(float(agg.avg_duration_ms or 0.0), 2) if total_runs > 0 else 0.0,
        total_rows_extracted=int(agg.total_rows_extracted or 0),
        total_rows_loaded=int(agg.total_rows_loaded or 0),
        total_rows_quarantined=int(agg.total_rows_quarantined or 0),
    )

    rows = session.execute(
        runs_stmt.order_by(PipelineRun.started_at.desc(), PipelineRun.created_at.desc()).limit(
            effective_limit
        )
    ).all()
    run_items = [
        ReportExportRunItem(
            run_id=str(run.id),
            pipeline_id=str(run.pipeline_id),
            pipeline_name=pipeline_name,
            status=run.status,
            trigger_type=run.trigger_type,
            started_at=run.started_at,
            finished_at=run.finished_at,
            duration_ms=int(run.duration_ms or 0),
            rows_extracted=int(run.rows_extracted or 0),
            rows_loaded=int(run.rows_loaded or 0),
            rows_quarantined=int(run.rows_quarantined or 0),
            quality_score=quality_score,
            schema_drift_detected=bool(drift_detected) if drift_detected is not None else False,
            error_summary=run.error_summary,
        )
        for run, pipeline_name, quality_score, drift_detected in rows
    ]
    return summary, run_items


def iter_export_csv_chunks(runs: list[ReportExportRunItem]) -> Iterator[str]:
    """Stream CSV output line-by-line with strict formula injection neutralization."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(CSV_EXPORT_HEADERS)
    yield buf.getvalue()
    buf.seek(0)
    buf.truncate(0)

    for item in runs:
        row_values = [
            sanitize_csv_cell(item.run_id),
            sanitize_csv_cell(item.pipeline_id),
            sanitize_csv_cell(item.pipeline_name),
            sanitize_csv_cell(item.status),
            sanitize_csv_cell(item.trigger_type),
            sanitize_csv_cell(item.started_at),
            sanitize_csv_cell(item.finished_at),
            sanitize_csv_cell(item.duration_ms),
            sanitize_csv_cell(item.rows_extracted),
            sanitize_csv_cell(item.rows_loaded),
            sanitize_csv_cell(item.rows_quarantined),
            sanitize_csv_cell(item.quality_score),
            sanitize_csv_cell(item.schema_drift_detected),
            sanitize_csv_cell(item.error_summary),
        ]
        writer.writerow(row_values)
        yield buf.getvalue()
        buf.seek(0)
        buf.truncate(0)
