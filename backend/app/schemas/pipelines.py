"""Pydantic request/response schemas for Slice 3 Pipelines CRUD, Trigger, and Processed Sample."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from app.engine.quality import validate_max_unique_keys
from app.worker.scheduler import validate_schedule

TARGET_DATASET_RE = re.compile(r"^[a-z][a-z0-9_]{1,62}$")


def _validate_quality_rules_bounds(rules: dict[str, Any]) -> dict[str, Any]:
    if "max_unique_keys" in rules and rules["max_unique_keys"] is not None:
        validate_max_unique_keys(rules["max_unique_keys"])
    return rules


def _validate_target_dataset_name(value: str) -> str:
    cleaned = value.strip()
    if not TARGET_DATASET_RE.fullmatch(cleaned):
        raise ValueError(
            "target_dataset deve começar com letra minúscula e conter apenas [a-z0-9_] (2 a 63 caracteres)."
        )
    return cleaned


class PipelineResponse(BaseModel):
    """Full representation of a configured pipeline (Demo + Admin)."""

    id: str
    slug: str
    name: str
    description: str | None
    source_id: str
    data_source_id: str
    data_source_name: str | None
    source_type: str | None
    target_dataset: str
    expected_schema_json: dict[str, Any]
    transform_rules_json: dict[str, Any]
    quality_rules_json: dict[str, Any]
    schedule_type: str
    schedule_expr: str | None
    schedule_cron: str | None
    next_run_at: datetime | None
    is_active: bool
    is_demo_seed: bool
    created_at: datetime
    updated_at: datetime


class PipelineListResponse(BaseModel):
    """Collection envelope for GET /api/v1/pipelines."""

    items: list[PipelineResponse]
    total: int


class PipelineCreateRequest(BaseModel):
    """Admin payload for creating a pipeline."""

    name: str = Field(..., min_length=1, max_length=255)
    slug: str | None = Field(default=None, max_length=120)
    description: str | None = None
    source_id: str = Field(..., min_length=1)
    target_dataset: str = Field(..., min_length=2, max_length=63)
    expected_schema_json: dict[str, Any] = Field(default_factory=dict)
    transform_rules_json: dict[str, Any] = Field(default_factory=dict)
    quality_rules_json: dict[str, Any] = Field(default_factory=dict)
    schedule_type: str = Field(default="manual")
    schedule_expr: str | None = None
    is_active: bool = True

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Nome do pipeline não pode ser vazio.")
        return cleaned

    @field_validator("target_dataset")
    @classmethod
    def _validate_target_dataset(cls, value: str) -> str:
        return _validate_target_dataset_name(value)

    @field_validator("quality_rules_json")
    @classmethod
    def _validate_quality_rules(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _validate_quality_rules_bounds(value)

    @model_validator(mode="after")
    def _validate_schedule_fields(self) -> PipelineCreateRequest:
        normalized_type, cleaned_expr = validate_schedule(self.schedule_type, self.schedule_expr)
        self.schedule_type = normalized_type
        self.schedule_expr = cleaned_expr
        return self


class PipelineUpdateRequest(BaseModel):
    """Admin payload for partially updating a pipeline."""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    source_id: str | None = None
    target_dataset: str | None = Field(default=None, min_length=2, max_length=63)
    expected_schema_json: dict[str, Any] | None = None
    transform_rules_json: dict[str, Any] | None = None
    quality_rules_json: dict[str, Any] | None = None
    schedule_type: str | None = None
    schedule_expr: str | None = None
    is_active: bool | None = None

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Nome do pipeline não pode ser vazio.")
        return cleaned

    @field_validator("target_dataset")
    @classmethod
    def _validate_target_dataset(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_target_dataset_name(value)

    @field_validator("quality_rules_json")
    @classmethod
    def _validate_quality_rules(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        return _validate_quality_rules_bounds(value)


class PipelineTriggerResponse(BaseModel):
    """202 Accepted payload returned when a pipeline run is enqueued."""

    run_id: str
    pipeline_id: str
    status: str
    job_id: str


class ProcessedSampleItem(BaseModel):
    """Single processed JSONB record returned by GET /api/v1/runs/{run_id}/processed-sample."""

    row_number: int
    record_key: str | None
    processed_payload: dict[str, Any]
    processed_at: datetime


class ProcessedSampleResponse(BaseModel):
    """Paginated processed records sample for a pipeline run."""

    run_id: str
    items: list[ProcessedSampleItem]
    total: int
    limit: int
    offset: int
