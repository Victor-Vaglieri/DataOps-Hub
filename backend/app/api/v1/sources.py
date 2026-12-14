"""Data Sources CRUD, persistent CSV upload, and connectivity test endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Query, Response, UploadFile, status
from sqlalchemy.orm import Session

from app.api.v1.deps import get_db, require_admin
from app.db.models import User
from app.schemas.sources import (
    ActiveCsvUploadResponse,
    DataSourceCreateRequest,
    DataSourceListResponse,
    DataSourceResponse,
    DataSourceUpdateRequest,
    SourceTestResponse,
)
from app.services import source_service

router = APIRouter(prefix="/sources", tags=["sources"])


@router.get("", response_model=DataSourceListResponse)
def list_sources_endpoint(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> DataSourceListResponse:
    """List data sources with sanitized metadata and active CSV upload info (Demo + Admin)."""
    items, total = source_service.list_sources(db, limit=limit, offset=offset)
    return DataSourceListResponse(items=items, total=total)


@router.get("/{source_id}", response_model=DataSourceResponse)
def get_source_endpoint(
    source_id: str,
    db: Session = Depends(get_db),
) -> DataSourceResponse:
    """Retrieve details for a single data source (Demo + Admin)."""
    return source_service.get_source(db, source_id)


@router.post("", response_model=DataSourceResponse, status_code=status.HTTP_201_CREATED)
def create_source_endpoint(
    payload: DataSourceCreateRequest,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> DataSourceResponse:
    """Create a CSV or REST data source (Admin-only)."""
    return source_service.create_source(db, payload)


@router.patch("/{source_id}", response_model=DataSourceResponse)
def update_source_endpoint(
    source_id: str,
    payload: DataSourceUpdateRequest,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> DataSourceResponse:
    """Partially update a data source, revalidating SSRF and re-encrypting credentials (Admin-only)."""
    return source_service.update_source(db, source_id, payload)


@router.delete("/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_source_endpoint(
    source_id: str,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> Response:
    """Delete a custom data source if not demo-seeded and not linked to pipelines (Admin-only)."""
    source_service.delete_source(db, source_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{source_id}/upload-csv",
    response_model=ActiveCsvUploadResponse,
    status_code=status.HTTP_201_CREATED,
)
def upload_csv_endpoint(
    source_id: str,
    file: UploadFile = File(...),
    admin_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ActiveCsvUploadResponse:
    """Upload and persist a UTF-8 CSV file (<= 2 MB) to PostgreSQL source_csv_uploads (Admin-only)."""
    return source_service.upload_csv_to_source(db, source_id, file, admin_user)


@router.post(
    "/{source_id}/upload-excel",
    response_model=ActiveCsvUploadResponse,
    status_code=status.HTTP_201_CREATED,
)
def upload_excel_endpoint(
    source_id: str,
    file: UploadFile = File(...),
    admin_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ActiveCsvUploadResponse:
    """Upload and persist a validated Excel .xlsx file (<= 2 MB) to PostgreSQL (Admin-only)."""
    return source_service.upload_excel_to_source(db, source_id, file, admin_user)


@router.post("/{source_id}/test", response_model=SourceTestResponse)
def test_source_endpoint(
    source_id: str,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> SourceTestResponse:
    """Run a safe connectivity and schema test on a CSV or REST data source (Admin-only)."""
    return source_service.test_source_connection(db, source_id)
