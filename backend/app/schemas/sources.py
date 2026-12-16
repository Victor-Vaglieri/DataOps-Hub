"""Pydantic v2 request and response schemas for Slice 2 Data Sources API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

SourceType = Literal["csv", "rest", "excel", "postgres"]


class ActiveCsvUploadResponse(BaseModel):
    """Sanitized metadata for the active CSV/Excel upload (never exposes content_bytes)."""

    id: str
    filename: str
    size_bytes: int
    sha256: str
    row_count: int
    file_format: str = "csv"
    uploaded_at: datetime


class DataSourceCreateRequest(BaseModel):
    """Admin request payload to create a CSV or REST data source."""

    name: str = Field(min_length=1, max_length=255)
    slug: str | None = Field(default=None, min_length=1, max_length=120)
    source_type: SourceType
    description: str | None = Field(default=None, max_length=2000)
    config: dict[str, Any] = Field(default_factory=dict)
    credentials: dict[str, str] | None = None
    is_active: bool = True


class DataSourceUpdateRequest(BaseModel):
    """Admin request payload to partially update a data source."""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    config: dict[str, Any] | None = None
    credentials: dict[str, str] | None = None
    is_active: bool | None = None


class DataSourceResponse(BaseModel):
    """Public/admin representation of a data source without leaking encrypted or raw secrets."""

    id: str
    slug: str
    name: str
    source_type: str
    description: str | None
    config: dict[str, Any]
    is_active: bool
    is_demo_seed: bool
    has_credentials: bool
    credential_keys: list[str]
    credentials_key_version: int | None
    last_tested_at: datetime | None
    last_test_status: str | None
    active_csv_upload: ActiveCsvUploadResponse | None
    created_at: datetime
    updated_at: datetime


class DataSourceListResponse(BaseModel):
    """Collection envelope for GET /api/v1/sources."""

    items: list[DataSourceResponse]
    total: int


class SourceTestResponse(BaseModel):
    """Sanitized connectivity and lightweight schema inspection result."""

    source_id: str
    source_type: str
    status: str
    last_test_status: str
    tested_at: datetime
    message: str
    latency_ms: int
    columns: list[str] = Field(default_factory=list)
    sample_row_count: int = 0
    dtypes: dict[str, str] = Field(default_factory=dict)
    http_status: int | None = None
    content_type: str | None = None
    size_bytes: int | None = None
    redirect_hops: int | None = None
    sheet_names: list[str] = Field(default_factory=list)
    active_sheet: str | None = None
    schema_name: str | None = None
    table_name: str | None = None
