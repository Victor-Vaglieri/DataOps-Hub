"""Admin-protected operational routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.v1.deps import get_db, require_admin
from app.db.models import User
from app.schemas.resources import SeedSummaryResponse
from app.services.seed_service import seed_demo_data

router = APIRouter(prefix="/admin", tags=["admin"])


@router.post("/seed", response_model=SeedSummaryResponse)
def trigger_demo_seed(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> SeedSummaryResponse:
    """Run deterministic, idempotent demo data seeding (Admin only)."""
    result = seed_demo_data(db)
    db.commit()
    return SeedSummaryResponse(status=str(result["status"]), created=dict(result["created"]))
