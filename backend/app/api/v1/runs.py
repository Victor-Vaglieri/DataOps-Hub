"""Pipeline run listing, consolidated detail, quality report, quarantine, logs, and processed sample."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.v1.deps import get_db
from app.db.models import (
    DatasetProcessedRecord,
    Incident,
    Pipeline,
    PipelineRun,
    QualityReport,
    QuarantineRecord,
    RunLog,
    User,
)
from app.schemas.pipelines import ProcessedSampleItem, ProcessedSampleResponse
from app.schemas.resources import (
    IncidentItem,
    PipelineRunDetailResponse,
    PipelineRunItem,
    PipelineRunListResponse,
    QualityReportResponse,
    QuarantineItem,
    QuarantineListResponse,
    RunLogItem,
    RunLogListResponse,
)

router = APIRouter(prefix="/runs", tags=["runs"])


def _parse_run_uuid_or_404(run_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(run_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Execução de pipeline não encontrada.",
        ) from exc


def _serialize_quality_report(report: QualityReport) -> QualityReportResponse:
    return QualityReportResponse(
        pipeline_run_id=str(report.pipeline_run_id),
        total_rows=int(report.total_rows or 0),
        valid_rows=int(report.valid_rows or 0),
        invalid_rows=int(report.invalid_rows or 0),
        duplicate_rows=int(report.duplicate_rows or 0),
        null_violations=int(report.null_violations or 0),
        type_violations=int(report.type_violations or 0),
        consistency_violations=int(report.consistency_violations or 0),
        quality_score=float(report.quality_score or 0.0),
        schema_drift_detected=bool(report.schema_drift_detected),
        schema_drift_details=dict(report.schema_drift_details or {}),
        rule_results_json=dict(report.rule_results_json or {}),
        checks_summary_json=dict(report.checks_summary_json or {}),
        created_at=report.created_at,
    )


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
        select(
            PipelineRun,
            Pipeline.name,
            QualityReport.quality_score,
            QualityReport.schema_drift_detected,
        )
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
            rows_loaded=int(run.rows_loaded if run.rows_loaded is not None else (run.rows_processed or 0)),
            rows_quarantined=run.rows_quarantined,
            quality_score=quality_score,
            schema_drift_detected=bool(drift_detected) if drift_detected is not None else False,
            error_summary=run.error_summary,
        )
        for run, pipeline_name, quality_score, drift_detected in rows
    ]
    return PipelineRunListResponse(items=items, total=total)


@router.get("/{run_id}", response_model=PipelineRunDetailResponse)
def get_run(
    run_id: str,
    db: Session = Depends(get_db),
) -> PipelineRunDetailResponse:
    """Return consolidated status, counters, quality report, and linked incidents for a single run."""
    parsed_id = _parse_run_uuid_or_404(run_id)
    row = db.execute(
        select(PipelineRun, Pipeline.name, QualityReport)
        .outerjoin(Pipeline, PipelineRun.pipeline_id == Pipeline.id)
        .outerjoin(QualityReport, QualityReport.pipeline_run_id == PipelineRun.id)
        .where(PipelineRun.id == parsed_id)
    ).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Execução de pipeline não encontrada.",
        )

    run, pipeline_name, quality_report = row

    incident_rows = db.execute(
        select(Incident, User.email)
        .outerjoin(User, Incident.resolved_by == User.id)
        .where(Incident.pipeline_run_id == parsed_id)
        .order_by(Incident.opened_at.desc())
    ).all()
    incidents = [
        IncidentItem(
            id=str(inc.id),
            pipeline_id=str(inc.pipeline_id),
            pipeline_name=pipeline_name,
            pipeline_run_id=str(inc.pipeline_run_id) if inc.pipeline_run_id is not None else None,
            category=inc.category,
            title=inc.title,
            description=inc.description,
            severity=inc.severity,
            status=inc.status,
            root_cause=inc.root_cause,
            opened_at=inc.opened_at,
            resolved_at=inc.resolved_at,
            resolved_by=str(inc.resolved_by) if inc.resolved_by is not None else None,
            resolved_by_email=resolved_email,
        )
        for inc, resolved_email in incident_rows
    ]

    return PipelineRunDetailResponse(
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
        rows_loaded=int(run.rows_loaded if run.rows_loaded is not None else (run.rows_processed or 0)),
        rows_quarantined=run.rows_quarantined,
        quality_score=quality_report.quality_score if quality_report is not None else None,
        schema_drift_detected=(
            bool(quality_report.schema_drift_detected) if quality_report is not None else False
        ),
        error_summary=run.error_summary,
        quality_report=_serialize_quality_report(quality_report) if quality_report is not None else None,
        incidents=incidents,
    )


@router.get("/{run_id}/logs", response_model=RunLogListResponse)
def get_run_logs(
    run_id: str,
    level: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> RunLogListResponse:
    """Return structured execution logs for a pipeline run with optional level filter and pagination."""
    parsed_id = _parse_run_uuid_or_404(run_id)
    if db.get(PipelineRun, parsed_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Execução de pipeline não encontrada.",
        )

    count_stmt = select(func.count(RunLog.id)).where(RunLog.pipeline_run_id == parsed_id)
    stmt = select(RunLog).where(RunLog.pipeline_run_id == parsed_id)

    if level:
        normalized_level = level.strip().upper()
        count_stmt = count_stmt.where(func.upper(RunLog.level) == normalized_level)
        stmt = stmt.where(func.upper(RunLog.level) == normalized_level)

    total = int(db.scalar(count_stmt) or 0)
    logs = list(
        db.scalars(stmt.order_by(RunLog.logged_at.asc(), RunLog.id.asc()).offset(offset).limit(limit)).all()
    )
    items = [
        RunLogItem(
            id=str(entry.id),
            level=entry.level,
            stage=entry.stage,
            message=entry.message,
            context_json=dict(entry.context_json or {}),
            logged_at=entry.logged_at,
        )
        for entry in logs
    ]
    return RunLogListResponse(
        run_id=str(parsed_id),
        items=items,
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{run_id}/quality", response_model=QualityReportResponse)
def get_run_quality(
    run_id: str,
    db: Session = Depends(get_db),
) -> QualityReportResponse:
    """Return the full Pandera quality report and schema drift diagnostics for a pipeline run."""
    parsed_id = _parse_run_uuid_or_404(run_id)
    if db.get(PipelineRun, parsed_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Execução de pipeline não encontrada.",
        )

    report = db.scalar(select(QualityReport).where(QualityReport.pipeline_run_id == parsed_id))
    if report is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Relatório de qualidade ainda não disponível para esta execução.",
        )
    return _serialize_quality_report(report)


@router.get("/{run_id}/quarantine", response_model=QuarantineListResponse)
def get_run_quarantine(
    run_id: str,
    rule_type: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> QuarantineListResponse:
    """Return paginated quarantined records for a pipeline run with optional rule_type filter."""
    parsed_id = _parse_run_uuid_or_404(run_id)
    if db.get(PipelineRun, parsed_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Execução de pipeline não encontrada.",
        )

    count_stmt = select(func.count(QuarantineRecord.id)).where(QuarantineRecord.pipeline_run_id == parsed_id)
    stmt = select(QuarantineRecord).where(QuarantineRecord.pipeline_run_id == parsed_id)

    if rule_type:
        normalized_rule = rule_type.strip().lower()
        rule_filter = or_(
            func.lower(QuarantineRecord.rule_type) == normalized_rule,
            func.lower(QuarantineRecord.rule_name) == normalized_rule,
        )
        count_stmt = count_stmt.where(rule_filter)
        stmt = stmt.where(rule_filter)

    total = int(db.scalar(count_stmt) or 0)
    records = list(
        db.scalars(
            stmt.order_by(QuarantineRecord.row_number.asc(), QuarantineRecord.id.asc())
            .offset(offset)
            .limit(limit)
        ).all()
    )
    items = [
        QuarantineItem(
            id=str(record.id),
            row_number=record.row_number,
            column_name=record.column_name,
            rule_type=record.rule_type if record.rule_type != "unknown" else record.rule_name,
            reason=record.error_message,
            raw_snapshot=dict(record.raw_payload_json or {}),
            created_at=record.created_at,
        )
        for record in records
    ]
    return QuarantineListResponse(
        run_id=str(parsed_id),
        items=items,
        total=total,
        limit=limit,
        offset=offset,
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
