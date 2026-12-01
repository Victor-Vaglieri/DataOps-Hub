"""Read-only resource schemas for pipelines, runs, incidents, and seed summary."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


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
    error_summary: str | None


class PipelineRunListResponse(BaseModel):
    """Collection envelope for GET /api/v1/runs."""

    items: list[PipelineRunItem]
    total: int


class IncidentItem(BaseModel):
    """Summary representation of an operational incident."""

    id: str
    pipeline_id: str
    pipeline_name: str | None
    pipeline_run_id: str | None
    title: str
    description: str
    severity: str
    status: str
    root_cause: str | None
    opened_at: datetime
    resolved_at: datetime | None


class IncidentListResponse(BaseModel):
    """Collection envelope for GET /api/v1/incidents."""

    items: list[IncidentItem]
    total: int


class SeedSummaryResponse(BaseModel):
    """Idempotent seed operation result."""

    status: str
    created: dict[str, int]
