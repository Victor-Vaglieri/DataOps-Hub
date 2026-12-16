"""Resource schemas for pipelines, runs, quality reports, quarantine, logs, incidents, and seed."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class PipelineItem(BaseModel):
    """Summary representation of a configured pipeline."""

    id: str
    slug: str
    name: str
    description: str | None
    data_source_id: str
    data_source_name: str | None
    source_type: str | None
    schedule_cron: str | None
    is_active: bool
    created_at: datetime


class PipelineListResponse(BaseModel):
    """Collection envelope for GET /api/v1/pipelines."""

    items: list[PipelineItem]
    total: int


class QualityReportResponse(BaseModel):
    """Full quality report and schema drift diagnostics for a pipeline run."""

    pipeline_run_id: str
    total_rows: int
    valid_rows: int
    invalid_rows: int
    duplicate_rows: int = 0
    null_violations: int = 0
    type_violations: int = 0
    consistency_violations: int = 0
    quality_score: float
    schema_drift_detected: bool = False
    schema_drift_details: dict[str, Any] = Field(default_factory=dict)
    rule_results_json: dict[str, Any] = Field(default_factory=dict)
    checks_summary_json: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class QuarantineItem(BaseModel):
    """Single quarantined record linked back to dataset_raw_records via row_number."""

    id: str
    row_number: int
    column_name: str | None
    rule_type: str
    reason: str
    raw_snapshot: dict[str, Any]
    created_at: datetime


class QuarantineListResponse(BaseModel):
    """Paginated quarantine collection for GET /api/v1/runs/{run_id}/quarantine."""

    run_id: str
    items: list[QuarantineItem]
    total: int
    limit: int
    offset: int


class RunLogItem(BaseModel):
    """Single structured log entry for a pipeline run."""

    id: str
    level: str
    stage: str
    message: str
    context_json: dict[str, Any]
    logged_at: datetime


class RunLogListResponse(BaseModel):
    """Paginated structured logs for GET /api/v1/runs/{run_id}/logs."""

    run_id: str
    items: list[RunLogItem]
    total: int
    limit: int
    offset: int


class IncidentItem(BaseModel):
    """Summary and detail representation of an operational incident."""

    id: str
    pipeline_id: str
    pipeline_name: str | None
    pipeline_run_id: str | None
    category: str = "pipeline_failure"
    title: str
    description: str
    severity: str
    status: str
    root_cause: str | None
    opened_at: datetime
    resolved_at: datetime | None
    resolved_by: str | None = None
    resolved_by_email: str | None = None


class IncidentListResponse(BaseModel):
    """Collection envelope for GET /api/v1/incidents."""

    items: list[IncidentItem]
    total: int


class IncidentUpdateRequest(BaseModel):
    """Admin-only PATCH payload for incident triage/resolution."""

    status: Literal["open", "acknowledged", "resolved"] | None = None
    root_cause: str | None = Field(default=None, max_length=2000)


class PipelineRunItem(BaseModel):
    """Summary representation of a historical or active pipeline run."""

    id: str
    pipeline_id: str
    pipeline_name: str | None
    status: str
    trigger_type: str
    attempt: int = 1
    started_at: datetime
    finished_at: datetime | None
    duration_ms: int
    rows_extracted: int
    rows_processed: int
    rows_loaded: int = 0
    rows_quarantined: int
    quality_score: float | None
    schema_drift_detected: bool = False
    error_summary: str | None


class PipelineRunDetailResponse(PipelineRunItem):
    """Consolidated run detail including quality report summary and linked incidents."""

    quality_report: QualityReportResponse | None = None
    incidents: list[IncidentItem] = Field(default_factory=list)


class PipelineRunListResponse(BaseModel):
    """Collection envelope for GET /api/v1/runs."""

    items: list[PipelineRunItem]
    total: int


class SeedSummaryResponse(BaseModel):
    """Idempotent seed operation result."""

    status: str
    created: dict[str, int]
    updated_dates: int = 0
