"""Analytics, time-series, export, and health response schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class OverviewMetricsResponse(BaseModel):
    """Aggregated SQL KPIs returned by GET /api/v1/analytics/overview."""

    total_runs: int
    success_count: int
    partial_success_count: int
    failed_count: int
    success_rate: float
    avg_duration_ms: float
    total_rows_processed: int
    total_rows_quarantined: int
    open_incidents: int


class TimeseriesPoint(BaseModel):
    """Single SQL-aggregated time-series bucket point."""

    bucket: str
    total_runs: int
    success_count: int
    partial_success_count: int
    failed_count: int
    avg_duration_ms: float
    rows_loaded: int
    rows_quarantined: int


class TimeseriesResponse(BaseModel):
    """Collection envelope returned by GET /api/v1/analytics/timeseries."""

    bucket: Literal["day", "hour"]
    items: list[TimeseriesPoint]
    total: int


class ReportExportSummary(BaseModel):
    """Summary aggregates bundled into JSON report exports."""

    total_runs: int
    success_count: int
    partial_success_count: int
    failed_count: int
    success_rate: float
    avg_duration_ms: float
    total_rows_extracted: int
    total_rows_loaded: int
    total_rows_quarantined: int


class ReportExportRunItem(BaseModel):
    """Single run record included in JSON/CSV report exports."""

    run_id: str
    pipeline_id: str
    pipeline_name: str | None
    status: str
    trigger_type: str
    started_at: datetime
    finished_at: datetime | None
    duration_ms: int
    rows_extracted: int
    rows_loaded: int
    rows_quarantined: int
    quality_score: float | None
    schema_drift_detected: bool
    error_summary: str | None


class HealthResponse(BaseModel):
    """Liveness and dependency status returned by GET /health."""

    status: Literal["ok", "degraded"]
    database: Literal["ok", "error"]
    worker: Literal["ok", "stale", "unknown"]
