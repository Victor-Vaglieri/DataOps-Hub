"""Read-only pipeline run listing endpoints (Demo + Admin)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.deps import get_db
from app.db.models import Pipeline, PipelineRun, QualityReport
from app.schemas.resources import PipelineRunItem, PipelineRunListResponse

router = APIRouter(prefix="/runs", tags=["runs"])


@router.get("", response_model=PipelineRunListResponse)
def list_runs(
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> PipelineRunListResponse:
    """List historical pipeline executions ordered by most recent first."""
    count_stmt = select(func.count(PipelineRun.id))
    stmt = (
        select(PipelineRun, Pipeline.name, QualityReport.quality_score)
        .outerjoin(Pipeline, PipelineRun.pipeline_id == Pipeline.id)
        .outerjoin(QualityReport, QualityReport.pipeline_run_id == PipelineRun.id)
    )

    if status:
        normalized_status = status.strip().upper()
        count_stmt = count_stmt.where(PipelineRun.status == normalized_status)
        stmt = stmt.where(PipelineRun.status == normalized_status)

    total = int(db.scalar(count_stmt) or 0)
    rows = db.execute(stmt.order_by(PipelineRun.started_at.desc()).offset(offset).limit(limit)).all()

    items = [
        PipelineRunItem(
            id=str(run.id),
            pipeline_id=str(run.pipeline_id),
            pipeline_name=pipeline_name,
            status=run.status,
            trigger_type=run.trigger_type,
            started_at=run.started_at,
            finished_at=run.finished_at,
            duration_ms=run.duration_ms,
            rows_extracted=run.rows_extracted,
            rows_processed=run.rows_processed,
            rows_quarantined=run.rows_quarantined,
            quality_score=quality_score,
            error_summary=run.error_summary,
        )
        for run, pipeline_name, quality_score in rows
    ]
    return PipelineRunListResponse(items=items, total=total)
