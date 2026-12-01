"""Transactional, retry-idempotent batch loader for dataset_raw_records and dataset_processed_records."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.db.base import utcnow
from app.db.models import DatasetProcessedRecord, DatasetRawRecord
from app.engine.transformer import serialize_jsonb_payload


def clear_run_records(session: Session, pipeline_run_id: uuid.UUID) -> None:
    """Delete all existing raw and processed records belonging to a single pipeline_run_id."""
    session.execute(
        delete(DatasetProcessedRecord).where(DatasetProcessedRecord.pipeline_run_id == pipeline_run_id)
    )
    session.execute(delete(DatasetRawRecord).where(DatasetRawRecord.pipeline_run_id == pipeline_run_id))
    session.flush()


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
