"""Transactional, retry-idempotent batch loader for dataset_raw_records and dataset_processed_records."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.db.base import utcnow
from app.db.models import DatasetProcessedRecord, DatasetRawRecord, QualityReport, QuarantineRecord
from app.engine.quality import QualityEvaluationSummary, QuarantineEntry
from app.engine.transformer import serialize_jsonb_payload


def clear_run_records(session: Session, pipeline_run_id: uuid.UUID) -> None:
    """Delete all existing raw and processed records belonging to a single pipeline_run_id."""
    session.execute(
        delete(DatasetProcessedRecord).where(DatasetProcessedRecord.pipeline_run_id == pipeline_run_id)
    )
    session.execute(delete(DatasetRawRecord).where(DatasetRawRecord.pipeline_run_id == pipeline_run_id))
    session.flush()


def clear_processed_records(session: Session, pipeline_run_id: uuid.UUID) -> None:
    """Delete only processed records for a run (used when quality policy blocks loading)."""
    session.execute(
        delete(DatasetProcessedRecord).where(DatasetProcessedRecord.pipeline_run_id == pipeline_run_id)
    )
    session.flush()


def clear_run_quality_artifacts(session: Session, pipeline_run_id: uuid.UUID) -> None:
    """Delete existing quality report and quarantine entries for a run (retry/re-run idempotency)."""
    session.execute(delete(QuarantineRecord).where(QuarantineRecord.pipeline_run_id == pipeline_run_id))
    session.execute(delete(QualityReport).where(QualityReport.pipeline_run_id == pipeline_run_id))
    session.flush()


def load_quarantine_entries(
    session: Session,
    pipeline_run_id: uuid.UUID,
    entries: Iterable[QuarantineEntry],
    *,
    batch_size: int = 200,
) -> int:
    """Persist quarantine entries in batches inside the caller's transaction."""
    if batch_size < 1:
        raise ValueError("batch_size must be >= 1.")

    now = utcnow()
    inserted = 0
    batch: list[QuarantineRecord] = []

    for entry in entries:
        batch.append(
            QuarantineRecord(
                pipeline_run_id=pipeline_run_id,
                row_number=int(entry.row_number),
                rule_name=entry.rule_type,
                rule_type=entry.rule_type,
                column_name=entry.column_name,
                error_message=entry.reason,
                raw_payload_json=serialize_jsonb_payload(entry.raw_snapshot),
                created_at=now,
            )
        )
        inserted += 1
        if len(batch) >= batch_size:
            session.add_all(batch)
            session.flush()
            batch.clear()

    if batch:
        session.add_all(batch)
        session.flush()
        batch.clear()

    return inserted


def save_quality_report(
    session: Session,
    pipeline_run_id: uuid.UUID,
    summary: QualityEvaluationSummary,
) -> QualityReport:
    """Replace any existing QualityReport for pipeline_run_id with the latest summary."""
    session.execute(delete(QualityReport).where(QualityReport.pipeline_run_id == pipeline_run_id))
    report = QualityReport(
        pipeline_run_id=pipeline_run_id,
        total_rows=int(summary.total_rows),
        valid_rows=int(summary.valid_rows),
        invalid_rows=int(summary.invalid_rows),
        duplicate_rows=int(summary.duplicate_rows),
        null_violations=int(summary.null_violations),
        type_violations=int(summary.type_violations),
        consistency_violations=int(summary.consistency_violations),
        schema_drift_detected=bool(summary.schema_drift_detected),
        schema_drift_details=serialize_jsonb_payload(summary.schema_drift_details),
        rule_results_json=serialize_jsonb_payload(summary.rule_results_json),
        quality_score=float(summary.quality_score),
        checks_summary_json=serialize_jsonb_payload(
            {
                "engine": "pandera",
                "status": summary.run_status,
                "invalid_rows": summary.invalid_rows,
                "schema_drift_detected": summary.schema_drift_detected,
            }
        ),
        created_at=utcnow(),
    )
    session.add(report)
    session.flush()
    return report


def load_run_records(
    session: Session,
    pipeline_run_id: uuid.UUID,
    *,
    raw_records: Iterable[tuple[int, dict[str, Any]]],
    processed_records: Iterable[tuple[int, str | None, dict[str, Any]]],
    batch_size: int = 200,
    clear_existing: bool = True,
) -> dict[str, int]:
    """Persist raw and processed JSONB records in batches within the caller's transaction.

    When ``clear_existing=True`` (default), all prior records for ``pipeline_run_id`` are deleted
    in the same transaction before inserting, guaranteeing zero duplicate rows on worker retries.
    This function never calls ``session.commit()`` so callers retain full atomic rollback control.
    """
    if batch_size < 1:
        raise ValueError("batch_size must be >= 1.")

    if clear_existing:
        clear_run_records(session, pipeline_run_id)

    now = utcnow()
    raw_inserted = 0
    raw_batch: list[DatasetRawRecord] = []

    for row_number, payload in raw_records:
        raw_batch.append(
            DatasetRawRecord(
                pipeline_run_id=pipeline_run_id,
                row_number=int(row_number),
                payload_json=serialize_jsonb_payload(payload),
                ingested_at=now,
            )
        )
        raw_inserted += 1
        if len(raw_batch) >= batch_size:
            session.add_all(raw_batch)
            session.flush()
            raw_batch.clear()

    if raw_batch:
        session.add_all(raw_batch)
        session.flush()
        raw_batch.clear()

    processed_inserted = 0
    processed_batch: list[DatasetProcessedRecord] = []

    for row_number, record_key, payload in processed_records:
        processed_batch.append(
            DatasetProcessedRecord(
                pipeline_run_id=pipeline_run_id,
                row_number=int(row_number),
                record_key=str(record_key) if record_key is not None else None,
                payload_json=serialize_jsonb_payload(payload),
                processed_at=now,
            )
        )
        processed_inserted += 1
        if len(processed_batch) >= batch_size:
            session.add_all(processed_batch)
            session.flush()
            processed_batch.clear()

    if processed_batch:
        session.add_all(processed_batch)
        session.flush()
        processed_batch.clear()

    return {
        "raw_inserted": raw_inserted,
        "processed_inserted": processed_inserted,
    }
