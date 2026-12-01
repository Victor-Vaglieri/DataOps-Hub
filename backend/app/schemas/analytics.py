"""Analytics and health response schemas."""

from __future__ import annotations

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


class HealthResponse(BaseModel):
    """Liveness and dependency status returned by GET /health."""

    status: Literal["ok", "degraded"]
    database: Literal["ok", "error"]
    worker: Literal["ok", "stale", "unknown"]
