"""Pipelines CRUD (Admin write / Demo+Admin read) and asynchronous trigger endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.api.v1.deps import get_db, get_optional_current_user, require_admin
from app.core.rate_limit import extract_client_identifier
from app.db.models import User
from app.schemas.pipelines import (
    PipelineCreateRequest,
    PipelineListResponse,
    PipelineResponse,
    PipelineTriggerResponse,
    PipelineUpdateRequest,
)
from app.services import pipeline_service

router = APIRouter(prefix="/pipelines", tags=["pipelines"])


@router.get("", response_model=PipelineListResponse)
def list_pipelines(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> PipelineListResponse:
    """List configured pipelines with full contract and linked source metadata (Demo + Admin)."""
    items, total = pipeline_service.list_pipelines(db, limit=limit, offset=offset)
    return PipelineListResponse(items=items, total=total)


@router.get("/{pipeline_id}", response_model=PipelineResponse)
def get_pipeline(
    pipeline_id: str,
    db: Session = Depends(get_db),
) -> PipelineResponse:
    """Return full details for a single configured pipeline (Demo + Admin)."""
    return pipeline_service.get_pipeline(db, pipeline_id)


@router.post("", response_model=PipelineResponse, status_code=status.HTTP_201_CREATED)
def create_pipeline(
    payload: PipelineCreateRequest,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> PipelineResponse:
    """Create a new data pipeline (Admin-only)."""
    return pipeline_service.create_pipeline(db, payload)


@router.patch("/{pipeline_id}", response_model=PipelineResponse)
def update_pipeline(
    pipeline_id: str,
    payload: PipelineUpdateRequest,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> PipelineResponse:
    """Partially update an existing pipeline and recalculate schedule next_run_at (Admin-only)."""
    return pipeline_service.update_pipeline(db, pipeline_id, payload)


@router.delete("/{pipeline_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_pipeline(
    pipeline_id: str,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> Response:
    """Delete a custom pipeline (Admin-only; demo-seeded pipelines return 403)."""
    pipeline_service.delete_pipeline(db, pipeline_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{pipeline_id}/trigger",
    response_model=PipelineTriggerResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def trigger_pipeline(
    pipeline_id: str,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User | None = Depends(get_optional_current_user),
    db: Session = Depends(get_db),
) -> PipelineTriggerResponse:
    """Enqueue an asynchronous pipeline execution into PostgreSQL job_queue (202 Accepted)."""
    client_id = extract_client_identifier(request)
    return pipeline_service.trigger_pipeline(
        db,
        pipeline_id,
        current_user=current_user,
        idempotency_key=idempotency_key,
        client_id=client_id,
    )
