"""End-to-end worker job executor: extract -> Pandas+Pandera transform -> idempotent JSONB load."""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any

import httpx
from pandera.errors import SchemaError, SchemaErrors
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.encryption import CredentialsEncryptionError
from app.core.ssrf import SSRFBlockedError
from app.db.base import utcnow
from app.db.models import DataSource, JobQueue, Pipeline, PipelineRun, RunLog
from app.engine.connectors import UpstreamHttpStatusError, extract_source_chunks
from app.engine.loader import (
    clear_processed_records,
    clear_run_quality_artifacts,
    clear_run_records,
    load_quarantine_entries,
    load_run_records,
    save_quality_report,
)
from app.engine.postgres_reader import PostgresConnectorError
from app.engine.quality import (
    MAX_UNIQUE_KEYS_CEILING,
    QualityEvaluationSummary,
    QualityEvaluator,
    QualityMemoryLimitError,
)
from app.engine.schema_drift import SchemaDriftResult, detect_schema_drift
from app.engine.transformer import (
    compute_record_key,
    dataframe_to_jsonb_records,
    transform_dataframe,
)
from app.services.incident_service import create_or_get_incident, generate_incidents_for_run
from app.worker.queue import complete_job, fail_or_retry_job

logger = logging.getLogger(__name__)

_DECLARATIVE_QUALITY_KEYS = frozenset(
    {
        "not_null",
        "unique_keys",
        "formats",
        "consistency",
        "failure_policy",
        "max_error_ratio",
        "max_unique_keys",
        "block_on_missing_columns",
        "block_on_schema_drift",
    }
)

_MAX_SAFE_SUMMARY_LEN = 280
_SAFE_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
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


class TransientExecutionError(RuntimeError):
    """Explicit transient execution error eligible for exponential-backoff retry."""


_TRANSIENT_EXCEPTIONS = (
    TransientExecutionError,
    httpx.TimeoutException,
    httpx.ConnectError,
    httpx.NetworkError,
    httpx.RemoteProtocolError,
    httpx.TransportError,
    TimeoutError,
    ConnectionError,
    OperationalError,
)

_PERMANENT_EXCEPTIONS = (
    SSRFBlockedError,
    CredentialsEncryptionError,
    SchemaError,
    SchemaErrors,
    ValueError,
    KeyError,
    TypeError,
)


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _is_permanent_error(exc: Exception) -> bool:
    if isinstance(exc, UpstreamHttpStatusError):
        return not exc.is_transient
    if isinstance(exc, PostgresConnectorError):
        return not exc.is_transient
    if isinstance(exc, _TRANSIENT_EXCEPTIONS):
        return False
    if isinstance(exc, _PERMANENT_EXCEPTIONS):
        return True
    return True


def _safe_identifier(raw: Any) -> str | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if _SAFE_IDENTIFIER_RE.fullmatch(text):
        return text
    return None


def _redact_and_truncate(text: str, *, max_length: int = _MAX_SAFE_SUMMARY_LEN) -> str:
    cleaned = " ".join(text.split())
    for pattern, replacement in _SENSITIVE_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    if len(cleaned) > max_length:
        return cleaned[: max_length - 3].rstrip() + "..."
    return cleaned


def _extract_pandera_metadata(exc: SchemaError) -> list[str]:
    details: list[str] = []
    schema_obj = getattr(exc, "schema", None)
    col_name = _safe_identifier(getattr(schema_obj, "name", None))
    if col_name:
        details.append(f"coluna={col_name}")

    check_obj = getattr(exc, "check", None)
    rule_name = _safe_identifier(getattr(check_obj, "name", None))
    if rule_name:
        details.append(f"regra={rule_name}")

    reason_obj = getattr(exc, "reason_code", None)
    reason_name = _safe_identifier(getattr(reason_obj, "name", None))
    if reason_name:
        details.append(f"motivo={reason_name}")
    return details


def sanitize_execution_error(exc: Exception, *, stage: str | None = None) -> tuple[str, str]:
    """Return ``(error_type, safe_summary)`` with structural metadata only (no cell data or secrets)."""
    error_type = _safe_identifier(type(exc).__name__) or "ExecutionError"
    safe_stage = _safe_identifier(stage) or "execute"

    if isinstance(exc, SchemaError):
        details = _extract_pandera_metadata(exc)
        suffix = f" ({', '.join(details)})" if details else ""
        summary = f"{error_type}: Falha de validação de contrato Pandera na etapa '{safe_stage}'{suffix}."
    elif isinstance(exc, SchemaErrors):
        nested_errors = getattr(exc, "schema_errors", None)
        count = len(nested_errors) if isinstance(nested_errors, list) else 0
        cols: list[str] = []
        if isinstance(nested_errors, list):
            for item in nested_errors:
                col_name = _safe_identifier(getattr(getattr(item, "schema", None), "name", None))
                if col_name and col_name not in cols:
                    cols.append(col_name)
                if len(cols) >= 5:
                    break
        detail_parts: list[str] = []
        if count > 0:
            detail_parts.append(f"erros={count}")
        if cols:
            detail_parts.append(f"colunas={','.join(cols)}")
        suffix = f" ({'; '.join(detail_parts)})" if detail_parts else ""
        summary = f"{error_type}: Múltiplas violações de contrato Pandera na etapa '{safe_stage}'{suffix}."
    elif isinstance(exc, SSRFBlockedError):
        summary = f"{error_type}: Requisição REST bloqueada pela política anti-SSRF na etapa '{safe_stage}'."
    elif isinstance(exc, CredentialsEncryptionError):
        summary = f"{error_type}: Falha ao autenticar ou descriptografar credenciais na etapa '{safe_stage}'."
    elif isinstance(exc, UpstreamHttpStatusError):
        summary = (
            f"{error_type}: Endpoint REST retornou status HTTP {int(exc.status_code)} "
            f"na etapa '{safe_stage}'."
        )
    elif isinstance(exc, PostgresConnectorError):
        safe_category = _safe_identifier(exc.category) or "query"
        summary = f"{error_type}: Falha no conector PostgreSQL ({safe_category}) na etapa '{safe_stage}'."
    elif isinstance(exc, httpx.TimeoutException):
        summary = f"{error_type}: Tempo limite excedido na comunicação externa na etapa '{safe_stage}'."
    elif isinstance(exc, httpx.HTTPError):
        summary = f"{error_type}: Falha de comunicação HTTP externa na etapa '{safe_stage}'."
    elif isinstance(exc, (TransientExecutionError, TimeoutError, ConnectionError)):
        summary = f"{error_type}: Falha transitória de execução na etapa '{safe_stage}'."
    elif isinstance(exc, OperationalError):
        summary = f"{error_type}: Falha transitória de banco de dados na etapa '{safe_stage}'."
    elif isinstance(exc, SQLAlchemyError):
        summary = f"{error_type}: Erro de persistência em banco de dados na etapa '{safe_stage}'."
    elif isinstance(exc, KeyError):
        summary = f"{error_type}: Coluna ou chave obrigatória ausente na etapa '{safe_stage}'."
    elif isinstance(exc, QualityMemoryLimitError):
        summary = (
            f"{error_type}: Limite de memória para rastreamento de chaves únicas excedido "
            f"na etapa '{safe_stage}'."
        )
    elif isinstance(exc, ValueError):
        summary = f"{error_type}: Erro de validação ou conversão de dados na etapa '{safe_stage}'."
    elif isinstance(exc, TypeError):
        summary = f"{error_type}: Incompatibilidade de tipos durante a etapa '{safe_stage}'."
    else:
        summary = f"{error_type}: Erro inesperado durante a execução na etapa '{safe_stage}'."

    return error_type, _redact_and_truncate(summary)


def _append_run_log(
    session: Session,
    run_id: Any,
    *,
    level: str,
    stage: str,
    message: str,
    context_json: dict[str, Any] | None = None,
) -> None:
    session.add(
        RunLog(
            pipeline_run_id=run_id,
            level=level,
            stage=stage,
            message=message[:_MAX_SAFE_SUMMARY_LEN],
            context_json=context_json or {},
            logged_at=utcnow(),
        )
    )


def _has_declarative_quality_rules(quality_rules: dict[str, Any]) -> bool:
    return any(key in quality_rules for key in _DECLARATIVE_QUALITY_KEYS)


def _merge_schema_drift(
    accumulated: SchemaDriftResult,
    chunk_drift: SchemaDriftResult,
) -> SchemaDriftResult:
    """Merge schema drift findings across chunks without duplicating columns, preserving order."""
    added_columns = list(accumulated.added_columns)
    for col in chunk_drift.added_columns:
        if col not in added_columns:
            added_columns.append(col)

    missing_columns = list(accumulated.missing_columns)
    for col in chunk_drift.missing_columns:
        if col not in missing_columns:
            missing_columns.append(col)

    seen_type_cols = {str(item["column"]) for item in accumulated.type_changes}
    type_changes = [dict(item) for item in accumulated.type_changes]
    for item in chunk_drift.type_changes:
        col = str(item["column"])
        if col not in seen_type_cols:
            seen_type_cols.add(col)
            type_changes.append(dict(item))

    return SchemaDriftResult(
        detected=bool(
            accumulated.detected or chunk_drift.detected or added_columns or missing_columns or type_changes
        ),
        added_columns=added_columns,
        missing_columns=missing_columns,
        type_changes=type_changes,
    )


def _build_safe_quality_summary_message(summary: QualityEvaluationSummary) -> str:
    policy = str(summary.rule_results_json.get("policy") or "quarantine_partial")
    if summary.rule_results_json.get("schema_drift_blocking"):
        missing = summary.schema_drift_details.get("missing_columns") or []
        suffix = f" (colunas ausentes: {','.join(str(c) for c in missing[:5])})" if missing else ""
        return _redact_and_truncate(f"QualityPolicyFailed: Schema drift bloqueante detectado{suffix}.")
    if summary.run_status == "FAILED":
        return _redact_and_truncate(
            f"QualityPolicyFailed: Política '{policy}' bloqueou carga "
            f"({summary.invalid_rows}/{summary.total_rows} linhas inválidas, "
            f"score={summary.quality_score:.1f}%)."
        )
    return _redact_and_truncate(
        f"Concluído parcialmente: {summary.valid_rows}/{summary.total_rows} linhas válidas carregadas "
        f"e {summary.invalid_rows} em quarentena (score={summary.quality_score:.1f}%)."
    )


def execute_job(
    session: Session,
    job: JobQueue,
    worker_id: str,
    *,
    chunksize: int | None = None,
    batch_size: int | None = None,
) -> PipelineRun | None:
    """Execute a claimed job end-to-end with quality/quarantine evaluation and sanitized errors."""
    settings = get_settings()
    effective_chunksize = chunksize or settings.worker_chunk_size
    effective_batch_size = batch_size or settings.worker_load_batch_size

    run = session.get(PipelineRun, job.pipeline_run_id)
    if run is None:
        fail_or_retry_job(
            session,
            job,
            "PipelineRunNotFound: Execução vinculada ao job não encontrada.",
            permanent=True,
        )
        return None

    started_at = utcnow()
    attempt_number = max(int(job.attempts or 1), 1)
    run.status = "RUNNING"
    run.attempt = attempt_number
    run.started_at = started_at
    run.finished_at = None
    run.rows_extracted = 0
    run.rows_loaded = 0
    run.rows_processed = 0
    run.rows_quarantined = 0
    run.error_summary = None
    _append_run_log(
        session,
        run.id,
        level="INFO",
        stage="start",
        message=f"Execução iniciada pelo worker '{worker_id}' (tentativa {attempt_number}).",
        context_json={"worker_id": worker_id, "attempt": attempt_number, "job_id": str(job.id)},
    )
    session.flush()

    current_stage = "load_metadata"
    pipeline: Pipeline | None = None
    try:
        pipeline = session.get(Pipeline, run.pipeline_id)
        if pipeline is None:
            raise ValueError("Pipeline not found")

        source = session.get(DataSource, pipeline.data_source_id)
        if source is None:
            raise ValueError("Data source not found")

        transform_rules = dict(pipeline.transform_rules_json or {})
        expected_schema = dict(pipeline.expected_schema_json or {})
        quality_rules = dict(pipeline.quality_rules_json or {})
        use_quality_engine = _has_declarative_quality_rules(quality_rules)

        raw_key_fields = transform_rules.get("record_key_fields")
        key_fields = (
            [str(field) for field in raw_key_fields if str(field).strip()]
            if isinstance(raw_key_fields, list)
            else None
        )

        evaluator: QualityEvaluator | None = (
            QualityEvaluator(
                expected_schema=expected_schema if expected_schema else None,
                quality_rules=quality_rules,
                max_unique_keys=MAX_UNIQUE_KEYS_CEILING,
            )
            if use_quality_engine
            else None
        )

        rows_extracted = 0
        rows_loaded = 0
        chunk_count = 0
        legacy_drift = SchemaDriftResult(detected=False)

        # Wrap chunk extraction/transformation/quality/loading inside a transactional savepoint so any
        # failure on chunk N atomically rolls back chunks 1..N-1 without aborting the outer session.
        nested = session.begin_nested()
        try:
            current_stage = "extract"
            chunk_iter = extract_source_chunks(session, source, chunksize=effective_chunksize)
            for chunk_idx, raw_chunk in enumerate(chunk_iter):
                chunk_count += 1
                if chunk_idx == 0:
                    clear_run_quality_artifacts(session, run.id)

                current_stage = "transform"
                raw_payloads = dataframe_to_jsonb_records(raw_chunk)
                raw_records = [
                    (int(row_num), payload)
                    for row_num, payload in zip(raw_chunk.index, raw_payloads, strict=True)
                ]

                if evaluator is not None:
                    transformed_df = transform_dataframe(
                        raw_chunk,
                        transform_rules=transform_rules,
                        expected_schema=None,
                    )
                    current_stage = "quality"
                    chunk_quality = evaluator.evaluate_chunk(transformed_df)
                    valid_df = chunk_quality.valid_df
                else:
                    transformed_df = transform_dataframe(
                        raw_chunk,
                        transform_rules=transform_rules,
                        expected_schema=expected_schema if expected_schema else None,
                    )
                    if expected_schema and not (transformed_df.empty and len(transformed_df.columns) == 0):
                        legacy_drift = _merge_schema_drift(
                            legacy_drift,
                            detect_schema_drift(transformed_df, expected_schema),
                        )
                    chunk_quality = None
                    valid_df = transformed_df

                proc_payloads = dataframe_to_jsonb_records(valid_df)
                processed_records = [
                    (
                        int(row_num),
                        compute_record_key(payload, key_fields=key_fields, row_number=int(row_num)),
                        payload,
                    )
                    for row_num, payload in zip(valid_df.index, proc_payloads, strict=True)
                ]

                current_stage = "load"
                load_summary = load_run_records(
                    session,
                    run.id,
                    raw_records=raw_records,
                    processed_records=processed_records,
                    batch_size=effective_batch_size,
                    clear_existing=(chunk_idx == 0),
                )
                if chunk_quality is not None and chunk_quality.quarantine_entries:
                    load_quarantine_entries(
                        session,
                        run.id,
                        chunk_quality.quarantine_entries,
                        batch_size=effective_batch_size,
                    )

                rows_extracted += load_summary["raw_inserted"]
                rows_loaded += load_summary["processed_inserted"]
                current_stage = "extract"

            if chunk_count == 0:
                current_stage = "load"
                clear_run_records(session, run.id)
                clear_run_quality_artifacts(session, run.id)

            current_stage = "quality"
            if evaluator is not None:
                quality_summary = evaluator.finalize()
                if not quality_summary.should_load_valid_rows:
                    clear_processed_records(session, run.id)
                    rows_loaded = 0
            else:
                quality_summary = QualityEvaluationSummary(
                    total_rows=rows_extracted,
                    valid_rows=rows_loaded,
                    invalid_rows=0,
                    duplicate_rows=0,
                    null_violations=0,
                    type_violations=0,
                    consistency_violations=0,
                    schema_drift_detected=legacy_drift.detected,
                    schema_drift_details=legacy_drift.to_dict(),
                    rule_results_json={"engine": "pandera", "policy": "strict", "violations_by_rule": {}},
                    quality_score=100.0,
                    run_status="SUCCESS",
                    should_load_valid_rows=True,
                )

            save_quality_report(session, run.id, quality_summary)

            if nested.is_active:
                nested.commit()
        except Exception:
            if nested.is_active:
                nested.rollback()
            raise

        current_stage = "complete"
        finished_at = utcnow()
        duration_ms = max(int((finished_at - _ensure_utc(started_at)).total_seconds() * 1000), 0)

        run.rows_extracted = rows_extracted
        run.rows_loaded = rows_loaded
        run.rows_processed = rows_loaded
        run.rows_quarantined = quality_summary.invalid_rows
        run.finished_at = finished_at
        run.duration_ms = duration_ms

        if quality_summary.schema_drift_detected:
            drift_details = quality_summary.schema_drift_details
            added_cnt = len(drift_details.get("added_columns", []))
            missing_cnt = len(drift_details.get("missing_columns", []))
            type_cnt = len(drift_details.get("type_changes", []))
            _append_run_log(
                session,
                run.id,
                level="WARNING",
                stage="schema_drift",
                message=_redact_and_truncate(
                    f"Schema drift detectado: +{added_cnt} adicionadas, "
                    f"-{missing_cnt} ausentes, {type_cnt} mudanças de tipo."
                ),
                context_json=drift_details,
            )

        if quality_summary.run_status == "FAILED":
            safe_quality_msg = _build_safe_quality_summary_message(quality_summary)
            run.status = "FAILED"
            run.error_summary = safe_quality_msg
            _append_run_log(
                session,
                run.id,
                level="ERROR",
                stage="quality",
                message=safe_quality_msg,
                context_json={
                    "worker_id": worker_id,
                    "chunks": chunk_count,
                    "rows_extracted": rows_extracted,
                    "rows_loaded": 0,
                    "rows_quarantined": quality_summary.invalid_rows,
                    "quality_score": quality_summary.quality_score,
                    "duration_ms": duration_ms,
                },
            )
            fail_or_retry_job(session, job, safe_quality_msg, permanent=True)
            generate_incidents_for_run(
                session,
                pipeline=pipeline,
                run=run,
                quality_summary=quality_summary,
            )
            session.flush()
            return run

        run.status = quality_summary.run_status
        run.error_summary = (
            _build_safe_quality_summary_message(quality_summary)
            if quality_summary.run_status == "PARTIAL_SUCCESS"
            else None
        )

        complete_level = "WARNING" if quality_summary.run_status == "PARTIAL_SUCCESS" else "INFO"
        complete_msg = (
            _build_safe_quality_summary_message(quality_summary)
            if quality_summary.run_status == "PARTIAL_SUCCESS"
            else (
                f"Pipeline concluído com sucesso: {rows_extracted} linhas extraídas, "
                f"{rows_loaded} linhas carregadas em {duration_ms} ms."
            )
        )
        _append_run_log(
            session,
            run.id,
            level=complete_level,
            stage="complete",
            message=complete_msg,
            context_json={
                "worker_id": worker_id,
                "chunks": chunk_count,
                "rows_extracted": rows_extracted,
                "rows_loaded": rows_loaded,
                "rows_quarantined": quality_summary.invalid_rows,
                "quality_score": quality_summary.quality_score,
                "duration_ms": duration_ms,
            },
        )
        complete_job(session, job)
        generate_incidents_for_run(
            session,
            pipeline=pipeline,
            run=run,
            quality_summary=quality_summary,
        )
        session.flush()

        logger.info(
            "Pipeline job executed",
            extra={
                "job_id": str(job.id),
                "pipeline_run_id": str(run.id),
                "worker_id": worker_id,
                "run_status": run.status,
                "rows_extracted": rows_extracted,
                "rows_loaded": rows_loaded,
                "rows_quarantined": quality_summary.invalid_rows,
                "duration_ms": duration_ms,
            },
        )
        return run

    except Exception as exc:
        is_permanent = _is_permanent_error(exc)
        error_type, safe_summary = sanitize_execution_error(exc, stage=current_stage)

        if isinstance(exc, SQLAlchemyError) or not session.is_active:
            session.rollback()

        refreshed_job = session.get(JobQueue, job.id)
        if refreshed_job is None:
            return None
        refreshed_run = session.get(PipelineRun, refreshed_job.pipeline_run_id)

        if refreshed_run is not None:
            # Defense-in-depth cleanup: guarantee zero partial records remain for failed/retried runs.
            clear_run_records(session, refreshed_run.id)
            clear_run_quality_artifacts(session, refreshed_run.id)
            refreshed_run.rows_extracted = 0
            refreshed_run.rows_loaded = 0
            refreshed_run.rows_processed = 0
            refreshed_run.rows_quarantined = 0
            _append_run_log(
                session,
                refreshed_run.id,
                level="ERROR",
                stage=current_stage,
                message=safe_summary,
                context_json={
                    "worker_id": worker_id,
                    "attempt": int(refreshed_job.attempts or 1),
                    "permanent": is_permanent,
                    "error_type": error_type,
                    "stage": current_stage,
                    "error_summary": safe_summary,
                },
            )

        fail_or_retry_job(session, refreshed_job, safe_summary, permanent=is_permanent)
        if refreshed_job.status == "DEAD" and refreshed_run is not None:
            refreshed_pipeline = session.get(Pipeline, refreshed_run.pipeline_id)
            if refreshed_pipeline is not None:
                create_or_get_incident(
                    session,
                    pipeline_id=refreshed_pipeline.id,
                    pipeline_run_id=refreshed_run.id,
                    category="pipeline_failure",
                    severity="high",
                    title=f"Falha na execução do pipeline '{refreshed_pipeline.name}'",
                    description=safe_summary,
                )
        session.flush()
        logger.warning(
            "Pipeline job execution failed",
            extra={
                "job_id": str(refreshed_job.id),
                "pipeline_run_id": str(refreshed_job.pipeline_run_id),
                "worker_id": worker_id,
                "permanent": is_permanent,
                "error_type": error_type,
                "stage": current_stage,
            },
        )
        return refreshed_run
