"""Pipeline run listing, single-run status, and paginated processed sample endpoints."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.deps import get_db
from app.db.models import DatasetProcessedRecord, Pipeline, PipelineRun, QualityReport
from app.schemas.pipelines import ProcessedSampleItem, ProcessedSampleResponse
from app.schemas.resources import PipelineRunItem, PipelineRunListResponse

router = APIRouter(prefix="/runs", tags=["runs"])


def _parse_run_uuid_or_404(run_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(run_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Execução de pipeline não encontrada.",
        ) from exc


@router.get("", response_model=PipelineRunListResponse)
def list_runs(
    run_status: str | None = Query(default=None, alias="status"),
    pipeline_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> PipelineRunListResponse:
    """List historical and active pipeline executions ordered by most recent first."""
    count_stmt = select(func.count(PipelineRun.id))
    stmt = (
        select(PipelineRun, Pipeline.name, QualityReport.quality_score)
        .outerjoin(Pipeline, PipelineRun.pipeline_id == Pipeline.id)
        .outerjoin(QualityReport, QualityReport.pipeline_run_id == PipelineRun.id)
    )

    if run_status:
        normalized_status = run_status.strip().upper()
        count_stmt = count_stmt.where(PipelineRun.status == normalized_status)
        stmt = stmt.where(PipelineRun.status == normalized_status)

    if pipeline_id:
        try:
            parsed_pipeline_id = uuid.UUID(pipeline_id)
        except ValueError:
            return PipelineRunListResponse(items=[], total=0)
        count_stmt = count_stmt.where(PipelineRun.pipeline_id == parsed_pipeline_id)
        stmt = stmt.where(PipelineRun.pipeline_id == parsed_pipeline_id)

    total = int(db.scalar(count_stmt) or 0)
    rows = db.execute(
        stmt.order_by(PipelineRun.started_at.desc(), PipelineRun.created_at.desc())
        .offset(offset)
        .limit(limit)
    ).all()

    items = [
        PipelineRunItem(
            id=str(run.id),
            pipeline_id=str(run.pipeline_id),
            pipeline_name=pipeline_name,
            status=run.status,
            trigger_type=run.trigger_type,
            attempt=int(run.attempt or 1),
            started_at=run.started_at,
            finished_at=run.finished_at,
            duration_ms=run.duration_ms,
            rows_extracted=run.rows_extracted,
            rows_processed=run.rows_processed,
            rows_loaded=int(run.rows_loaded or run.rows_processed or 0),
            rows_quarantined=run.rows_quarantined,
            quality_score=quality_score,
            error_summary=run.error_summary,
        )
        for run, pipeline_name, quality_score in rows
    ]
    return PipelineRunListResponse(items=items, total=total)


@router.get("/{run_id}", response_model=PipelineRunItem)
def get_run(
    run_id: str,
    db: Session = Depends(get_db),
) -> PipelineRunItem:
    """Return current status and counters for a single pipeline execution."""
    parsed_id = _parse_run_uuid_or_404(run_id)
    row = db.execute(
        select(PipelineRun, Pipeline.name, QualityReport.quality_score)
        .outerjoin(Pipeline, PipelineRun.pipeline_id == Pipeline.id)
        .outerjoin(QualityReport, QualityReport.pipeline_run_id == PipelineRun.id)
        .where(PipelineRun.id == parsed_id)
    ).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Execução de pipeline não encontrada.",
        )

    run, pipeline_name, quality_score = row
    return PipelineRunItem(
        id=str(run.id),
        pipeline_id=str(run.pipeline_id),
        pipeline_name=pipeline_name,
        status=run.status,
        trigger_type=run.trigger_type,
        attempt=int(run.attempt or 1),
        started_at=run.started_at,
        finished_at=run.finished_at,
        duration_ms=run.duration_ms,
        rows_extracted=run.rows_extracted,
        rows_processed=run.rows_processed,
        rows_loaded=int(run.rows_loaded or run.rows_processed or 0),
        rows_quarantined=run.rows_quarantined,
        quality_score=quality_score,
        error_summary=run.error_summary,
    )


@router.get("/{run_id}/processed-sample", response_model=ProcessedSampleResponse)
def get_run_processed_sample(
    run_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> ProcessedSampleResponse:
    """Return paginated processed JSONB records persisted for a specific pipeline run."""
    parsed_id = _parse_run_uuid_or_404(run_id)
    run = db.get(PipelineRun, parsed_id)
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Execução de pipeline não encontrada.",
        )

    total = int(
        db.scalar(
            select(func.count(DatasetProcessedRecord.id)).where(
                DatasetProcessedRecord.pipeline_run_id == parsed_id
            )
        )
        or 0
    )
    records = list(
        db.scalars(
            select(DatasetProcessedRecord)
            .where(DatasetProcessedRecord.pipeline_run_id == parsed_id)
            .order_by(DatasetProcessedRecord.row_number.asc())
            .offset(offset)
            .limit(limit)
        ).all()
    )

    items = [
        ProcessedSampleItem(
            row_number=record.row_number,
            record_key=record.record_key,
            processed_payload=dict(record.payload_json or {}),
            processed_at=record.processed_at,
        )
        for record in records
    ]
    return ProcessedSampleResponse(
        run_id=str(parsed_id),
        items=items,
        total=total,
        limit=limit,
        offset=offset,
    )
