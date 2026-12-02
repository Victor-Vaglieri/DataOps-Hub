"""Idempotent operational incident generation and Admin lifecycle transitions."""

from __future__ import annotations

import re
import uuid
from typing import Literal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.base import utcnow
from app.db.models import Incident, Pipeline, PipelineRun, User
from app.engine.quality import QualityEvaluationSummary

IncidentStatus = Literal["open", "acknowledged", "resolved"]

_MAX_TITLE_LEN = 240
_MAX_DESC_LEN = 1000
_SENSITIVE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]+"), r"\1 [REDACTED]"),
    (
        re.compile(
            r"(?i)\b(authorization|api[_-]?key|x-api-key|token|password|passwd|secret)\s*[:=]\s*[^\s,;\"']+"
        ),
        r"\1=[REDACTED]",
    ),
    (re.compile(r"(?i)([a-z][a-z0-9+.-]*://)([^/\s@]+)@"), r"\1[REDACTED]@"),
    (re.compile(r"\?[^\s\"']+"), "?[REDACTED]"),
)


def sanitize_incident_text(text: str, *, max_length: int = _MAX_DESC_LEN) -> str:
    """Redact credentials/tokens/query-strings and cap length for safe persistence."""
    cleaned = " ".join((text or "").split())
    for pattern, replacement in _SENSITIVE_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    if len(cleaned) > max_length:
        return cleaned[: max_length - 3].rstrip() + "..."
    return cleaned


def create_or_get_incident(
    session: Session,
    *,
    pipeline_id: uuid.UUID,
    pipeline_run_id: uuid.UUID | None,
    category: str,
    severity: str,
    title: str,
    description: str,
) -> Incident:
    """Create an incident idempotently keyed by (pipeline_run_id, category)."""
    normalized_category = category.strip().lower() or "pipeline_failure"
    if pipeline_run_id is not None:
        existing = session.scalar(
            select(Incident).where(
                Incident.pipeline_run_id == pipeline_run_id,
                Incident.category == normalized_category,
            )
        )
        if existing is not None:
            return existing

    now = utcnow()
    incident = Incident(
        pipeline_id=pipeline_id,
        pipeline_run_id=pipeline_run_id,
        category=normalized_category,
        severity=severity.strip().lower(),
        status="open",
        title=sanitize_incident_text(title, max_length=_MAX_TITLE_LEN),
        description=sanitize_incident_text(description, max_length=_MAX_DESC_LEN),
        opened_at=now,
        created_at=now,
        updated_at=now,
    )
    try:
        with session.begin_nested():
            session.add(incident)
            session.flush()
        return incident
    except IntegrityError:
        if pipeline_run_id is not None:
            existing = session.scalar(
                select(Incident).where(
                    Incident.pipeline_run_id == pipeline_run_id,
                    Incident.category == normalized_category,
                )
            )
            if existing is not None:
                return existing
        raise


def generate_incidents_for_run(
    session: Session,
    *,
    pipeline: Pipeline,
    run: PipelineRun,
    quality_summary: QualityEvaluationSummary,
) -> list[Incident]:
    """Generate idempotent operational incidents for schema drift, quality failures, or partial quarantine."""
    created_or_existing: list[Incident] = []

    if quality_summary.schema_drift_detected:
        drift = quality_summary.schema_drift_details
        added = drift.get("added_columns") or []
        missing = drift.get("missing_columns") or []
        type_changes = drift.get("type_changes") or []
        changed_cols = [str(item.get("column")) for item in type_changes if isinstance(item, dict)]

        parts: list[str] = []
        if missing:
            parts.append(f"colunas ausentes={','.join(str(c) for c in missing[:10])}")
        if added:
            parts.append(f"colunas adicionais={','.join(str(c) for c in added[:10])}")
        if changed_cols:
            parts.append(f"alterações de tipo={','.join(changed_cols[:10])}")
        details_text = "; ".join(parts) if parts else "alterações estruturais detectadas"

        is_blocking = bool(quality_summary.rule_results_json.get("schema_drift_blocking", False))
        created_or_existing.append(
            create_or_get_incident(
                session,
                pipeline_id=pipeline.id,
                pipeline_run_id=run.id,
                category="schema_drift",
                severity="critical" if is_blocking else "high",
                title=f"Schema drift detectado no pipeline '{pipeline.name}'",
                description=(
                    f"Execução {run.id} identificou schema drift ({details_text}). "
                    f"Status resultante: {run.status}."
                ),
            )
        )

    if run.status == "FAILED":
        if quality_summary.invalid_rows > 0:
            created_or_existing.append(
                create_or_get_incident(
                    session,
                    pipeline_id=pipeline.id,
                    pipeline_run_id=run.id,
                    category="data_quality",
                    severity="critical",
                    title=f"Falha de qualidade bloqueou carga do pipeline '{pipeline.name}'",
                    description=(
                        f"Execução {run.id} falhou na política de qualidade: "
                        f"{quality_summary.invalid_rows}/{quality_summary.total_rows} linhas inválidas "
                        f"(score={quality_summary.quality_score:.2f}%, 0 registros carregados)."
                    ),
                )
            )
        elif not quality_summary.schema_drift_detected:
            created_or_existing.append(
                create_or_get_incident(
                    session,
                    pipeline_id=pipeline.id,
                    pipeline_run_id=run.id,
                    category="pipeline_failure",
                    severity="high",
                    title=f"Falha na execução do pipeline '{pipeline.name}'",
                    description=run.error_summary or f"Execução {run.id} encerrada com status FAILED.",
                )
            )
    elif run.status == "PARTIAL_SUCCESS" and quality_summary.invalid_rows > 0:
        ratio = quality_summary.invalid_rows / max(quality_summary.total_rows, 1)
        severity = "high" if ratio >= 0.5 else "medium"
        created_or_existing.append(
            create_or_get_incident(
                session,
                pipeline_id=pipeline.id,
                pipeline_run_id=run.id,
                category="data_quality",
                severity=severity,
                title=(
                    f"Quarentena parcial no pipeline '{pipeline.name}' "
                    f"({quality_summary.invalid_rows} registros)"
                ),
                description=(
                    f"Execução {run.id} concluída parcialmente: {quality_summary.valid_rows} linhas válidas "
                    f"carregadas e {quality_summary.invalid_rows} enviadas à quarentena "
                    f"(duplicados={quality_summary.duplicate_rows}, nulos={quality_summary.null_violations}, "
                    f"tipo/formato={quality_summary.type_violations}, "
                    f"consistência={quality_summary.consistency_violations})."
                ),
            )
        )

    return created_or_existing


def update_incident_status(
    session: Session,
    incident: Incident,
    *,
    new_status: IncidentStatus | None = None,
    root_cause: str | None = None,
    root_cause_provided: bool = False,
    actor: User,
) -> Incident:
    """Apply an Admin status transition and maintain resolved_at / resolved_by invariants."""
    now = utcnow()
    if new_status is not None:
        normalized = new_status.strip().lower()
        incident.status = normalized
        if normalized == "resolved":
            incident.resolved_at = now
            incident.resolved_by = actor.id
        elif normalized in {"open", "acknowledged"}:
            incident.resolved_at = None
            incident.resolved_by = None

    if root_cause_provided:
        incident.root_cause = (
            sanitize_incident_text(root_cause, max_length=2000) if root_cause is not None else None
        )

    incident.updated_at = now
    session.flush()
    return incident
