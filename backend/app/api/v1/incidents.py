"""Read-only operational incidents listing endpoints (Demo + Admin)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.deps import get_db
from app.db.models import Incident, Pipeline
from app.schemas.resources import IncidentItem, IncidentListResponse

router = APIRouter(prefix="/incidents", tags=["incidents"])


@router.get("", response_model=IncidentListResponse)
def list_incidents(
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> IncidentListResponse:
    """List operational incidents ordered by most recently opened first."""
    count_stmt = select(func.count(Incident.id))
    stmt = select(Incident, Pipeline.name).outerjoin(Pipeline, Incident.pipeline_id == Pipeline.id)

    if status:
        normalized_status = status.strip().lower()
        count_stmt = count_stmt.where(Incident.status == normalized_status)
        stmt = stmt.where(Incident.status == normalized_status)

    total = int(db.scalar(count_stmt) or 0)
    rows = db.execute(stmt.order_by(Incident.opened_at.desc()).offset(offset).limit(limit)).all()

    items = [
        IncidentItem(
            id=str(incident.id),
            pipeline_id=str(incident.pipeline_id),
            pipeline_name=pipeline_name,
            pipeline_run_id=str(incident.pipeline_run_id) if incident.pipeline_run_id is not None else None,
            title=incident.title,
            description=incident.description,
            severity=incident.severity,
            status=incident.status,
            root_cause=incident.root_cause,
            opened_at=incident.opened_at,
            resolved_at=incident.resolved_at,
        )
        for incident, pipeline_name in rows
    ]
    return IncidentListResponse(items=items, total=total)
