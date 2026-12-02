"""Analytics endpoints powered by SQL aggregations (overview + dual-dialect timeseries)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.v1.deps import get_db
from app.schemas.analytics import OverviewMetricsResponse, TimeseriesResponse
from app.services.analytics_service import get_overview_metrics, get_timeseries_metrics

router = APIRouter(prefix="/analytics", tags=["analytics"])


@router.get("/overview", response_model=OverviewMetricsResponse)
def analytics_overview(
    date_from: datetime | None = Query(default=None, alias="from"),
    date_to: datetime | None = Query(default=None, alias="to"),
    db: Session = Depends(get_db),
) -> OverviewMetricsResponse:
    """Return aggregated overview KPIs with optional ISO-8601 from/to date filters."""
    return get_overview_metrics(db, date_from=date_from, date_to=date_to)


@router.get("/timeseries", response_model=TimeseriesResponse)
def analytics_timeseries(
    date_from: datetime | None = Query(default=None, alias="from"),
    date_to: datetime | None = Query(default=None, alias="to"),
    bucket: Literal["day", "hour"] = Query(default="day"),
    pipeline_id: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> TimeseriesResponse:
    """Return chronologically ordered SQL time-series buckets (day or hour)."""
    return get_timeseries_metrics(
        db,
        bucket=bucket,
        date_from=date_from,
        date_to=date_to,
        pipeline_id=pipeline_id,
    )
