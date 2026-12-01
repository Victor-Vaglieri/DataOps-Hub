"""Domain service for Pipelines CRUD, validation, scheduling, and asynchronous trigger enqueueing."""

from __future__ import annotations

import logging
import re
import uuid
from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.rate_limit import enforce_rate_limit
from app.db.models import DataSource, JobQueue, Pipeline, PipelineRun, User
from app.schemas.pipelines import (
    PipelineCreateRequest,
    PipelineResponse,
    PipelineTriggerResponse,
    PipelineUpdateRequest,
)
from app.worker.scheduler import compute_next_run_at, validate_schedule

logger = logging.getLogger(__name__)

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slugify(value: str) -> str:
    cleaned = _SLUG_RE.sub("-", value.strip().lower()).strip("-")
    return (cleaned or "pipeline")[:100]


def _generate_unique_slug(db: Session, requested_slug: str | None, name: str) -> str:
    base = _slugify(requested_slug or name)
    candidate = base
    suffix = 2
    while db.scalar(select(Pipeline.id).where(Pipeline.slug == candidate)) is not None:
        candidate = f"{base[:100]}-{suffix}"
        suffix += 1
    return candidate


def _parse_uuid_or_404(raw_id: str, label: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{label} não encontrado.",
        ) from exc


def _get_pipeline_or_404(db: Session, pipeline_id: str) -> Pipeline:
    parsed_id = _parse_uuid_or_404(pipeline_id, "Pipeline")
    pipeline = db.scalar(select(Pipeline).where(Pipeline.id == parsed_id))
    if pipeline is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Pipeline não encontrado.",
        )
    return pipeline


def _get_source_or_404(db: Session, source_id: str) -> DataSource:
    parsed_id = _parse_uuid_or_404(source_id, "Fonte de dados")
    source = db.scalar(select(DataSource).where(DataSource.id == parsed_id))
    if source is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Fonte de dados vinculada não encontrada.",
        )
    return source


def _serialize_pipeline(
    pipeline: Pipeline,
    *,
    source_name: str | None,
    source_type: str | None,
) -> PipelineResponse:
    return PipelineResponse(
        id=str(pipeline.id),
        slug=pipeline.slug,
        name=pipeline.name,
        description=pipeline.description,
        source_id=str(pipeline.data_source_id),
        data_source_id=str(pipeline.data_source_id),
        data_source_name=source_name,
        source_type=source_type,
        target_dataset=pipeline.target_dataset,
        expected_schema_json=dict(pipeline.expected_schema_json or {}),
        transform_rules_json=dict(pipeline.transform_rules_json or {}),
        quality_rules_json=dict(pipeline.quality_rules_json or {}),
        schedule_type=pipeline.schedule_type,
        schedule_expr=pipeline.schedule_expr,
        schedule_cron=pipeline.schedule_expr if pipeline.schedule_type == "cron" else pipeline.schedule_cron,
        next_run_at=pipeline.next_run_at,
        is_active=bool(pipeline.is_active),
        is_demo_seed=bool(pipeline.is_demo_seed),
        created_at=pipeline.created_at,
        updated_at=pipeline.updated_at,
    )


def list_pipelines(
    db: Session,
    *,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[PipelineResponse], int]:
    """List configured pipelines with linked data source metadata."""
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
        _serialize_pipeline(pipeline, source_name=source_name, source_type=source_type)
        for pipeline, source_name, source_type in rows
    ]
    return items, total


def get_pipeline(db: Session, pipeline_id: str) -> PipelineResponse:
    """Return full details for a single pipeline."""
    pipeline = _get_pipeline_or_404(db, pipeline_id)
    source = db.get(DataSource, pipeline.data_source_id)
    return _serialize_pipeline(
        pipeline,
        source_name=source.name if source is not None else None,
        source_type=source.source_type if source is not None else None,
    )


def create_pipeline(db: Session, payload: PipelineCreateRequest) -> PipelineResponse:
    """Create a custom pipeline (Admin-only) and calculate initial next_run_at."""
    source = _get_source_or_404(db, payload.source_id)
    now = datetime.now(UTC)

    try:
        schedule_type, schedule_expr = validate_schedule(payload.schedule_type, payload.schedule_expr)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc

    next_run_at = compute_next_run_at(schedule_type, schedule_expr, base_time=now)
    slug = _generate_unique_slug(db, payload.slug, payload.name)

    pipeline = Pipeline(
        slug=slug,
        name=payload.name.strip(),
        description=payload.description,
        data_source_id=source.id,
        target_dataset=payload.target_dataset,
        expected_schema_json=dict(payload.expected_schema_json or {}),
        transform_rules_json=dict(payload.transform_rules_json or {}),
        quality_rules_json=dict(payload.quality_rules_json or {}),
        schedule_type=schedule_type,
        schedule_expr=schedule_expr,
        next_run_at=next_run_at,
        schedule_cron=schedule_expr if schedule_type == "cron" else None,
        quality_contract_json=dict(payload.quality_rules_json or {}),
        transformation_config_json=dict(payload.transform_rules_json or {}),
        is_active=payload.is_active,
        is_demo_seed=False,
        created_at=now,
        updated_at=now,
    )
    db.add(pipeline)
    db.commit()
    db.refresh(pipeline)

    logger.info(
        "Created custom pipeline",
        extra={
            "pipeline_id": str(pipeline.id),
            "source_id": str(source.id),
            "target_dataset": pipeline.target_dataset,
            "schedule_type": pipeline.schedule_type,
        },
    )
    return _serialize_pipeline(pipeline, source_name=source.name, source_type=source.source_type)


def update_pipeline(
    db: Session,
    pipeline_id: str,
    payload: PipelineUpdateRequest,
) -> PipelineResponse:
    """Partially update a pipeline and recalculate next_run_at when schedule fields change."""
    pipeline = _get_pipeline_or_404(db, pipeline_id)
    fields = payload.model_fields_set

    if "source_id" in fields and payload.source_id is not None:
        new_source = _get_source_or_404(db, payload.source_id)
        pipeline.data_source_id = new_source.id

    if "name" in fields and payload.name is not None:
        pipeline.name = payload.name.strip()
    if "description" in fields:
        pipeline.description = payload.description
    if "target_dataset" in fields and payload.target_dataset is not None:
        pipeline.target_dataset = payload.target_dataset
    if "expected_schema_json" in fields and payload.expected_schema_json is not None:
        pipeline.expected_schema_json = dict(payload.expected_schema_json)
    if "transform_rules_json" in fields and payload.transform_rules_json is not None:
        pipeline.transform_rules_json = dict(payload.transform_rules_json)
        pipeline.transformation_config_json = dict(payload.transform_rules_json)
    if "quality_rules_json" in fields and payload.quality_rules_json is not None:
        pipeline.quality_rules_json = dict(payload.quality_rules_json)
        pipeline.quality_contract_json = dict(payload.quality_rules_json)
    if "is_active" in fields and payload.is_active is not None:
        pipeline.is_active = payload.is_active

    schedule_changed = "schedule_type" in fields or "schedule_expr" in fields
    if schedule_changed:
        candidate_type = (
            payload.schedule_type
            if "schedule_type" in fields and payload.schedule_type is not None
            else pipeline.schedule_type
        )
        if candidate_type.strip().lower() == "manual" and "schedule_expr" not in fields:
            candidate_expr = None
        elif "schedule_expr" in fields:
            candidate_expr = payload.schedule_expr
        else:
            candidate_expr = pipeline.schedule_expr

        try:
            validated_type, validated_expr = validate_schedule(candidate_type, candidate_expr)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from exc

        pipeline.schedule_type = validated_type
        pipeline.schedule_expr = validated_expr
        pipeline.schedule_cron = validated_expr if validated_type == "cron" else None
        pipeline.next_run_at = compute_next_run_at(
            validated_type,
            validated_expr,
            base_time=datetime.now(UTC),
        )

    pipeline.updated_at = datetime.now(UTC)
    db.commit()
    db.refresh(pipeline)

    source = db.get(DataSource, pipeline.data_source_id)
    logger.info(
        "Updated pipeline",
        extra={
            "pipeline_id": str(pipeline.id),
            "schedule_type": pipeline.schedule_type,
            "is_active": pipeline.is_active,
        },
    )
    return _serialize_pipeline(
        pipeline,
        source_name=source.name if source is not None else None,
        source_type=source.source_type if source is not None else None,
    )


def delete_pipeline(db: Session, pipeline_id: str) -> None:
    """Delete a custom pipeline (Admin-only); demo-seeded pipelines are protected with 403."""
    pipeline = _get_pipeline_or_404(db, pipeline_id)
    if pipeline.is_demo_seed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Pipelines de demonstração (is_demo_seed=True) não podem ser excluídos.",
        )

    db.delete(pipeline)
    db.commit()
    logger.info("Deleted custom pipeline", extra={"pipeline_id": str(pipeline.id)})


def _scoped_idempotency_key(pipeline_id: uuid.UUID, raw_key: str | None) -> str | None:
    if not raw_key:
        return None
    cleaned = raw_key.strip()
    if not cleaned:
        return None
    prefix = f"trigger:{pipeline_id}:"
    return f"{prefix}{cleaned}"[:255]


def _lookup_existing_trigger(
    db: Session,
    pipeline_id: uuid.UUID,
    scoped_key: str,
) -> PipelineTriggerResponse | None:
    existing_run = db.scalar(
        select(PipelineRun).where(
            PipelineRun.pipeline_id == pipeline_id,
            PipelineRun.idempotency_key == scoped_key,
        )
    )
    if existing_run is None:
        return None
    existing_job = db.scalar(
        select(JobQueue)
        .where(JobQueue.pipeline_run_id == existing_run.id)
        .order_by(JobQueue.created_at.desc())
        .limit(1)
    )
    if existing_job is None:
        return None
    return PipelineTriggerResponse(
        run_id=str(existing_run.id),
        pipeline_id=str(pipeline_id),
        status=existing_run.status,
        job_id=str(existing_job.id),
    )


def trigger_pipeline(
    db: Session,
    pipeline_id: str,
    *,
    current_user: User | None,
    idempotency_key: str | None,
    client_id: str,
) -> PipelineTriggerResponse:
    """Enqueue an asynchronous pipeline run + job with RBAC, Idempotency-Key, and DB rate limiting."""
    pipeline = _get_pipeline_or_404(db, pipeline_id)
    is_admin = current_user is not None and current_user.role == "admin"

    if is_admin and current_user is not None:
        trigger_type = "manual"
        triggered_by: uuid.UUID | None = current_user.id
    else:
        if not pipeline.is_demo_seed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    "No Modo Demo apenas pipelines de demonstração podem ser disparados. "
                    "Faça login como Admin."
                ),
            )
        trigger_type = "demo"
        triggered_by = current_user.id if current_user is not None else None

    if not pipeline.is_active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Pipeline está inativo e não pode ser executado.",
        )

    scoped_key = _scoped_idempotency_key(pipeline.id, idempotency_key)
    if scoped_key is not None:
        existing = _lookup_existing_trigger(db, pipeline.id, scoped_key)
        if existing is not None:
            return existing

    settings = get_settings()
    if is_admin and current_user is not None:
        enforce_rate_limit(
            db,
            bucket_key=f"trigger:admin:{current_user.id}",
            max_requests=settings.admin_trigger_rate_limit_max_requests,
            window_seconds=settings.admin_trigger_rate_limit_window_seconds,
        )
    else:
        enforce_rate_limit(
            db,
            bucket_key=f"trigger:demo:{client_id}",
            max_requests=settings.demo_trigger_rate_limit_max_requests,
            window_seconds=settings.demo_trigger_rate_limit_window_seconds,
        )

    now = datetime.now(UTC)
    run = PipelineRun(
        pipeline_id=pipeline.id,
        idempotency_key=scoped_key,
        status="PENDING",
        trigger_type=trigger_type,
        triggered_by=triggered_by,
        attempt=1,
        started_at=now,
        created_at=now,
    )
    db.add(run)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        if scoped_key is not None:
            existing = _lookup_existing_trigger(db, pipeline.id, scoped_key)
            if existing is not None:
                return existing
        raise

    job = JobQueue(
        pipeline_run_id=run.id,
        job_type="pipeline_run",
        status="QUEUED",
        priority=10 if is_admin else 5,
        payload_json={
            "pipeline_id": str(pipeline.id),
            "run_id": str(run.id),
            "trigger_type": trigger_type,
        },
        attempts=0,
        max_attempts=3,
        available_at=now,
        created_at=now,
        updated_at=now,
    )
    db.add(job)
    db.commit()
    db.refresh(run)
    db.refresh(job)

    logger.info(
        "Enqueued pipeline trigger",
        extra={
            "pipeline_id": str(pipeline.id),
            "run_id": str(run.id),
            "job_id": str(job.id),
            "trigger_type": trigger_type,
        },
    )
    return PipelineTriggerResponse(
        run_id=str(run.id),
        pipeline_id=str(pipeline.id),
        status="PENDING",
        job_id=str(job.id),
    )
