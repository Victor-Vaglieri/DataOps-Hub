"""Hardening tests for Slice 3 worker executor atomicity and strict error sanitization."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pandas as pd
import pandera.pandas as pa
import pytest
import sqlalchemy as sa
from pandera.errors import SchemaError

from app.db.models import (
    DatasetProcessedRecord,
    DatasetRawRecord,
    DataSource,
    JobQueue,
    Pipeline,
    PipelineRun,
    RunLog,
    SourceCsvUpload,
)
from app.engine import loader
from app.worker import executor
from app.worker.executor import TransientExecutionError, execute_job, sanitize_execution_error
from app.worker.queue import claim_next_job


def _create_pipeline_and_job(
    db_session: Any,
    *,
    csv_bytes: bytes,
    expected_schema_json: dict[str, Any] | None = None,
    transform_rules_json: dict[str, Any] | None = None,
    max_attempts: int = 3,
) -> tuple[Pipeline, PipelineRun, JobQueue]:
    suffix = uuid.uuid4().hex[:8]
    source = DataSource(
        id=uuid.uuid4(),
        slug=f"hardening-src-{suffix}",
        name=f"Hardening Source {suffix}",
        source_type="csv",
        config_json={"delimiter": ",", "encoding": "utf-8"},
        is_demo_seed=False,
        is_active=True,
    )
    db_session.add(source)
    db_session.flush()

    db_session.add(
        SourceCsvUpload(
            data_source_id=source.id,
            filename="hardening.csv",
            content_sha256=hashlib.sha256(csv_bytes).hexdigest(),
            size_bytes=len(csv_bytes),
            row_count=max(len(csv_bytes.decode("utf-8").splitlines()) - 1, 0),
            content_bytes=csv_bytes,
            is_active=True,
        )
    )

    pipeline = Pipeline(
        id=uuid.uuid4(),
        slug=f"hardening-pipe-{suffix}",
        name=f"Hardening Pipeline {suffix}",
        data_source_id=source.id,
        target_dataset=f"hardening_ds_{suffix}",
        expected_schema_json=expected_schema_json if expected_schema_json is not None else {},
        transform_rules_json=transform_rules_json if transform_rules_json is not None else {},
        quality_rules_json={},
        schedule_type="manual",
        is_active=True,
        is_demo_seed=False,
    )
    db_session.add(pipeline)
    db_session.flush()

    now = datetime.now(UTC)
    run = PipelineRun(
        id=uuid.uuid4(),
        pipeline_id=pipeline.id,
        status="PENDING",
        trigger_type="manual",
    )
    db_session.add(run)
    db_session.flush()

    job = JobQueue(
        id=uuid.uuid4(),
        pipeline_run_id=run.id,
        job_type="pipeline_run",
        status="QUEUED",
        priority=5,
        payload_json={"pipeline_id": str(pipeline.id), "run_id": str(run.id)},
        attempts=0,
        max_attempts=max_attempts,
        available_at=now,
    )
    db_session.add(job)
    db_session.commit()
    return pipeline, run, job


def _count_run_records(db_session: Any, run_id: uuid.UUID) -> tuple[int, int]:
    raw_count = int(
        db_session.scalar(
            sa.select(sa.func.count(DatasetRawRecord.id)).where(DatasetRawRecord.pipeline_run_id == run_id)
        )
        or 0
    )
    proc_count = int(
        db_session.scalar(
            sa.select(sa.func.count(DatasetProcessedRecord.id)).where(
                DatasetProcessedRecord.pipeline_run_id == run_id
            )
        )
        or 0
    )
    return raw_count, proc_count


class TestExecutorAtomicRollbackOnMultiChunkFailure:
    """Verify savepoint rollback + defense-in-depth cleanup leaves zero partial records on failure."""

    def test_permanent_failure_on_second_chunk_rolls_back_first_chunk_completely(
        self, db_session: Any
    ) -> None:
        # Chunk 1 (rows 1-2) is valid; Chunk 2 (rows 3-4) violates Pandera non-nullable schema
        csv_bytes = b"order_id,amount\nORD-1,100.50\nORD-2,200.00\nORD-3,\nORD-4,400.00\n"
        _, run, job = _create_pipeline_and_job(
            db_session,
            csv_bytes=csv_bytes,
            expected_schema_json={
                "columns": {
                    "order_id": {"type": "str", "nullable": False},
                    "amount": {"type": "float", "nullable": False},
                }
            },
            transform_rules_json={"trim": ["order_id"], "cast": {"amount": "float"}},
            max_attempts=3,
        )

        claimed = claim_next_job(db_session, "worker-perm-chunk2", lease_seconds=60)
        assert claimed is not None
        execute_job(db_session, claimed, "worker-perm-chunk2", chunksize=2, batch_size=1)
        db_session.commit()

        db_session.refresh(run)
        db_session.refresh(job)
        raw_count, proc_count = _count_run_records(db_session, run.id)

        assert run.status == "FAILED"
        assert job.status == "DEAD"
        assert run.rows_extracted == 0
        assert run.rows_loaded == 0
        assert run.rows_processed == 0
        assert raw_count == 0
        assert proc_count == 0

    def test_transient_failure_on_second_chunk_exhausting_retries_leaves_zero_partial_records(
        self, db_session: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        csv_bytes = b"order_id,amount\nORD-1,10.00\nORD-2,20.00\nORD-3,30.00\nORD-4,40.00\n"
        _, run, job = _create_pipeline_and_job(
            db_session,
            csv_bytes=csv_bytes,
            expected_schema_json={
                "columns": {
                    "order_id": {"type": "str", "nullable": False},
                    "amount": {"type": "float", "nullable": False},
                }
            },
            transform_rules_json={"cast": {"amount": "float"}},
            max_attempts=2,
        )

        real_load = loader.load_run_records

        def _fail_on_second_chunk(session: Any, pipeline_run_id: Any, **kwargs: Any) -> dict[str, int]:
            # First chunk has clear_existing=True (inserts rows 1-2); second chunk fails transiently
            if kwargs.get("clear_existing") is False:
                raise httpx.TimeoutException("Transient DB/network stall on chunk 2")
            return real_load(session, pipeline_run_id, **kwargs)

        monkeypatch.setattr(executor, "load_run_records", _fail_on_second_chunk)

        # Attempt 1 -> re-queued with zero partial records persisted
        claimed_1 = claim_next_job(db_session, "worker-trans-1", lease_seconds=60)
        assert claimed_1 is not None and claimed_1.attempts == 1
        execute_job(db_session, claimed_1, "worker-trans-1", chunksize=2, batch_size=2)
        db_session.commit()

        db_session.refresh(run)
        db_session.refresh(job)
        assert job.status == "QUEUED"
        assert run.status == "PENDING"
        assert run.rows_loaded == 0
        assert _count_run_records(db_session, run.id) == (0, 0)

        # Attempt 2 -> exhausts max_attempts=2 -> DEAD + FAILED with zero partial records
        job.available_at = datetime.now(UTC) - timedelta(seconds=1)
        db_session.commit()

        claimed_2 = claim_next_job(db_session, "worker-trans-2", lease_seconds=60)
        assert claimed_2 is not None and claimed_2.attempts == 2
        execute_job(db_session, claimed_2, "worker-trans-2", chunksize=2, batch_size=2)
        db_session.commit()

        db_session.refresh(run)
        db_session.refresh(job)
        raw_count, proc_count = _count_run_records(db_session, run.id)

        assert job.status == "DEAD"
        assert run.status == "FAILED"
        assert run.rows_extracted == 0
        assert run.rows_loaded == 0
        assert raw_count == 0
        assert proc_count == 0


class TestExecutionErrorSanitization:
    """Verify persisted RunLog, error_summary, and last_error never leak raw cell values or secrets."""

    def test_persisted_errors_strip_sensitive_cell_values_and_bearer_tokens(
        self, db_session: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sensitive_cpf = "CPF=999.888.777-66"
        sensitive_token = "super-secret-jwt-token-998877"

        # Case 1: Pandas cast ValueError naturally embeds the raw cell value in str(exc)
        csv_with_pii = f"order_id,amount\nORD-1,{sensitive_cpf}\n".encode()
        _, run_pii, job_pii = _create_pipeline_and_job(
            db_session,
            csv_bytes=csv_with_pii,
            transform_rules_json={"cast": {"amount": "float"}},
            max_attempts=2,
        )

        claimed_pii = claim_next_job(db_session, "worker-sanitize-pii", lease_seconds=60)
        assert claimed_pii is not None
        execute_job(db_session, claimed_pii, "worker-sanitize-pii")
        db_session.commit()

        db_session.refresh(run_pii)
        db_session.refresh(job_pii)
        pii_logs = list(
            db_session.scalars(
                sa.select(RunLog).where(RunLog.pipeline_run_id == run_pii.id, RunLog.level == "ERROR")
            ).all()
        )
        assert len(pii_logs) == 1
        assert run_pii.status == "FAILED"
        assert job_pii.status == "DEAD"

        persisted_pii_blob = "\n".join(
            [
                run_pii.error_summary or "",
                job_pii.last_error or "",
                pii_logs[0].message,
                json.dumps(pii_logs[0].context_json),
            ]
        )
        assert sensitive_cpf not in persisted_pii_blob
        assert "999.888.777-66" not in persisted_pii_blob
        assert "ValueError" in (run_pii.error_summary or "")
        assert "transform" in (run_pii.error_summary or "")
        assert len(run_pii.error_summary or "") <= 280

        # Case 2: Pandera SchemaError with sensitive cell + Bearer token in failure_cases
        csv_with_secret_cell = (f"order_id,amount\nORD-1,Bearer {sensitive_token} {sensitive_cpf}\n").encode()
        _, run_pa, job_pa = _create_pipeline_and_job(
            db_session,
            csv_bytes=csv_with_secret_cell,
            expected_schema_json={
                "columns": {
                    "order_id": {"type": "str", "nullable": False},
                    "amount": {"type": "float", "nullable": False},
                }
            },
            transform_rules_json={},
            max_attempts=2,
        )

        claimed_pa = claim_next_job(db_session, "worker-sanitize-pandera", lease_seconds=60)
        assert claimed_pa is not None
        execute_job(db_session, claimed_pa, "worker-sanitize-pandera")
        db_session.commit()

        db_session.refresh(run_pa)
        db_session.refresh(job_pa)
        pa_logs = list(
            db_session.scalars(
                sa.select(RunLog).where(RunLog.pipeline_run_id == run_pa.id, RunLog.level == "ERROR")
            ).all()
        )
        assert len(pa_logs) == 1

        persisted_pa_blob = "\n".join(
            [
                run_pa.error_summary or "",
                job_pa.last_error or "",
                pa_logs[0].message,
                json.dumps(pa_logs[0].context_json),
            ]
        )
        assert sensitive_token not in persisted_pa_blob
        assert sensitive_cpf not in persisted_pa_blob
        assert "SchemaError" in (run_pa.error_summary or "")
        assert "coluna=amount" in (run_pa.error_summary or "")

        # Case 3: Upstream exception carrying Authorization header / URL credentials & query string
        _, run_tok, job_tok = _create_pipeline_and_job(
            db_session,
            csv_bytes=b"order_id,amount\nORD-1,10.0\n",
            max_attempts=1,
        )

        def _raise_secret_error(*_args: Any, **_kwargs: Any) -> Any:
            raise TransientExecutionError(
                f"Failed calling https://svc:pw123@api.example.com/v1?api_key=sk-leak-999 "
                f"with Authorization: Bearer {sensitive_token} and {sensitive_cpf}"
            )

        monkeypatch.setattr(executor, "extract_source_chunks", _raise_secret_error)
        claimed_tok = claim_next_job(db_session, "worker-sanitize-token", lease_seconds=60)
        assert claimed_tok is not None
        execute_job(db_session, claimed_tok, "worker-sanitize-token")
        db_session.commit()

        db_session.refresh(run_tok)
        db_session.refresh(job_tok)
        tok_logs = list(
            db_session.scalars(
                sa.select(RunLog).where(RunLog.pipeline_run_id == run_tok.id, RunLog.level == "ERROR")
            ).all()
        )
        assert len(tok_logs) == 1

        persisted_tok_blob = "\n".join(
            [
                run_tok.error_summary or "",
                job_tok.last_error or "",
                tok_logs[0].message,
                json.dumps(tok_logs[0].context_json),
            ]
        )
        for forbidden in (sensitive_token, sensitive_cpf, "pw123", "sk-leak-999"):
            assert forbidden not in persisted_tok_blob
        assert "TransientExecutionError" in (run_tok.error_summary or "")

    def test_sanitize_execution_error_preserves_pandera_structural_metadata_without_cell_values(
        self,
    ) -> None:
        secret_value = "CPF=999.888.777-66 Bearer super-secret-jwt-token"
        df = pd.DataFrame({"email": [secret_value]})
        schema = pa.DataFrameSchema({"email": pa.Column(int, nullable=False)})

        with pytest.raises(SchemaError) as exc_info:
            schema.validate(df)

        error_type, safe_summary = sanitize_execution_error(exc_info.value, stage="transform")
        assert error_type == "SchemaError"
        assert "coluna=email" in safe_summary
        assert "999.888.777-66" not in safe_summary
        assert "super-secret-jwt-token" not in safe_summary
        assert len(safe_summary) <= 280
