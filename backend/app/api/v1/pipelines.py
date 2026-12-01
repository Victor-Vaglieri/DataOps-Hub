"""Read-only pipeline listing endpoints (Demo + Admin)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.deps import get_db
from app.db.models import DataSource, Pipeline
from app.schemas.resources import PipelineItem, PipelineListResponse

router = APIRouter(prefix="/pipelines", tags=["pipelines"])


@router.get("", response_model=PipelineListResponse)
def list_pipelines(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> PipelineListResponse:
    """List configured pipelines with their linked data source metadata."""
    total = int(db.scalar(select(func.count(Pipeline.id))) or 0)
    stmt = (
        select(Pipeline, DataSource.name, DataSource.source_type)
        .outerjoin(DataSource, Pipeline.data_source_id == DataSource.id)
        .order_by(Pipeline.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    rows = db.execute(stmt).all()
    items = [
        PipelineItem(
            id=str(pipeline.id),
            slug=pipeline.slug,
            name=pipeline.name,
            description=pipeline.description,
            data_source_id=str(pipeline.data_source_id),
            data_source_name=source_name,
            source_type=source_type,
            schedule_cron=pipeline.schedule_cron,
            is_active=pipeline.is_active,
            created_at=pipeline.created_at,
        )
        for pipeline, source_name, source_type in rows
    ]
    return PipelineListResponse(items=items, total=total)
