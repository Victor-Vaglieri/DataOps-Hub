"""Operational incidents listing, detail (Demo + Admin), and Admin-only lifecycle PATCH endpoints."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.deps import get_db, require_admin
from app.db.models import Incident, Pipeline, User
from app.schemas.resources import IncidentItem, IncidentListResponse, IncidentUpdateRequest
from app.services.incident_service import update_incident_status

router = APIRouter(prefix="/incidents", tags=["incidents"])


def _parse_incident_uuid_or_404(incident_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(incident_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incidente não encontrado.",
        ) from exc


def _serialize_incident(
    incident: Incident,
    pipeline_name: str | None,
    resolved_by_email: str | None,
) -> IncidentItem:
    return IncidentItem(
        id=str(incident.id),
        pipeline_id=str(incident.pipeline_id),
        pipeline_name=pipeline_name,
        pipeline_run_id=str(incident.pipeline_run_id) if incident.pipeline_run_id is not None else None,
        category=incident.category,
        title=incident.title,
        description=incident.description,
        severity=incident.severity,
        status=incident.status,
        root_cause=incident.root_cause,
        opened_at=incident.opened_at,
        resolved_at=incident.resolved_at,
        resolved_by=str(incident.resolved_by) if incident.resolved_by is not None else None,
        resolved_by_email=resolved_by_email,
    )


@router.get("", response_model=IncidentListResponse)
def list_incidents(
    incident_status: str | None = Query(default=None, alias="status"),
    severity: str | None = Query(default=None),
    pipeline_id: str | None = Query(default=None),
    category: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> IncidentListResponse:
    """List operational incidents ordered by most recently opened first with multi-facet filters."""
    count_stmt = select(func.count(Incident.id))
    stmt = (
        select(Incident, Pipeline.name, User.email)
        .outerjoin(Pipeline, Incident.pipeline_id == Pipeline.id)
        .outerjoin(User, Incident.resolved_by == User.id)
    )

    if incident_status:
        normalized_status = incident_status.strip().lower()
        count_stmt = count_stmt.where(Incident.status == normalized_status)
        stmt = stmt.where(Incident.status == normalized_status)

    if severity:
        normalized_severity = severity.strip().lower()
        count_stmt = count_stmt.where(Incident.severity == normalized_severity)
        stmt = stmt.where(Incident.severity == normalized_severity)

    if category:
        normalized_category = category.strip().lower()
        count_stmt = count_stmt.where(Incident.category == normalized_category)
        stmt = stmt.where(Incident.category == normalized_category)

    if pipeline_id:
        try:
            parsed_pipeline_id = uuid.UUID(pipeline_id)
        except ValueError:
            return IncidentListResponse(items=[], total=0)
        count_stmt = count_stmt.where(Incident.pipeline_id == parsed_pipeline_id)
        stmt = stmt.where(Incident.pipeline_id == parsed_pipeline_id)

    total = int(db.scalar(count_stmt) or 0)
    rows = db.execute(
        stmt.order_by(Incident.opened_at.desc(), Incident.created_at.desc()).offset(offset).limit(limit)
    ).all()

    items = [
        _serialize_incident(incident, pipeline_name, resolved_email)
        for incident, pipeline_name, resolved_email in rows
    ]
    return IncidentListResponse(items=items, total=total)


@router.get("/{incident_id}", response_model=IncidentItem)
def get_incident(
    incident_id: str,
    db: Session = Depends(get_db),
) -> IncidentItem:
    """Return full details for a single operational incident (Demo + Admin)."""
    parsed_id = _parse_incident_uuid_or_404(incident_id)
    row = db.execute(
        select(Incident, Pipeline.name, User.email)
        .outerjoin(Pipeline, Incident.pipeline_id == Pipeline.id)
        .outerjoin(User, Incident.resolved_by == User.id)
        .where(Incident.id == parsed_id)
    ).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incidente não encontrado.",
        )

    incident, pipeline_name, resolved_email = row
    return _serialize_incident(incident, pipeline_name, resolved_email)


@router.patch("/{incident_id}", response_model=IncidentItem)
def patch_incident(
    incident_id: str,
    payload: IncidentUpdateRequest,
    db: Session = Depends(get_db),
    admin_user: User = Depends(require_admin),
) -> IncidentItem:
    """Update incident status (open/acknowledged/resolved) and optional root_cause (Admin-only)."""
    parsed_id = _parse_incident_uuid_or_404(incident_id)
    incident = db.get(Incident, parsed_id)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Incidente não encontrado.",
        )

    root_cause_provided = "root_cause" in payload.model_fields_set
    update_incident_status(
        db,
        incident,
        new_status=payload.status,
        root_cause=payload.root_cause,
        root_cause_provided=root_cause_provided,
        actor=admin_user,
    )
    db.commit()

    row = db.execute(
        select(Incident, Pipeline.name, User.email)
        .outerjoin(Pipeline, Incident.pipeline_id == Pipeline.id)
        .outerjoin(User, Incident.resolved_by == User.id)
        .where(Incident.id == parsed_id)
    ).one()
    updated_incident, pipeline_name, resolved_email = row
    return _serialize_incident(updated_incident, pipeline_name, resolved_email)
