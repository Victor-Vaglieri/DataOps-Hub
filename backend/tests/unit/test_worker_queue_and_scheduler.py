"""Unit tests for Slice 3 PostgreSQL SKIP LOCKED queue, worker executor, retries, and scheduler.

Approved Slice 3 Worker Contract:
- ``app.worker.queue``:
  - ``claim_next_job(session, worker_id, lease_seconds=60)``: claims 1 eligible job
    (``QUEUED`` with ``available_at <= now`` OR expired ``LEASED`` with ``leased_until < now``),
    ordered by ``priority DESC, available_at ASC``, using ``with_for_update(skip_locked=True)``,
    setting ``status='LEASED'``, ``leased_by``, ``leased_until``, and incrementing ``attempts``.
  - ``fail_or_retry_job(session, job, error_message, *, permanent=False)``: re-queues transient
    failures with exponential backoff (``available_at > now``) and ``pipeline_runs.status='PENDING'``
    while ``attempts < max_attempts``; marks ``job.status='DEAD'`` and ``pipeline_runs.status='FAILED'``
    on permanent failure or exhausted attempts.
- ``app.worker.executor``:
  - ``execute_job(session, job, worker_id)``: executes extract -> Pandas+Pandera transform ->
    idempotent JSONB load -> ``run_logs`` -> finalizes ``SUCCESS`` / ``COMPLETED`` with
    ``rows_extracted``, ``rows_loaded``, ``duration_ms``, ``started_at``, ``finished_at``.
- ``app.worker.scheduler``:
  - ``enqueue_due_schedules(session, now=...)``: enqueues due ``interval``/``cron`` pipelines
    (``next_run_at <= now``) with deterministic slot ``idempotency_key``, advances ``next_run_at``,
    and never duplicates runs or jobs when invoked repeatedly for the same ``now``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pandas as pd
import pytest
import sqlalchemy as sa

from app.core.encryption import encrypt_credentials
from app.core.ssrf import SafeRestResponse, SSRFBlockedError
from app.db.models import (
    DatasetProcessedRecord,
    DatasetRawRecord,
    DataSource,
    Incident,
    JobQueue,
    Pipeline,
    PipelineRun,
    QualityReport,
    RunLog,
    SourceCsvUpload,
)
from tests.conftest import _clear_settings_cache

TEST_ENCRYPTION_KEY = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode("ascii")

SAMPLE_ORDERS_CSV = (
    b"order_id,customer_email,amount,status\n"
    b" ORD-101 ,ana@example.com,120.50,paid\n"
    b" ORD-102 ,bruno@example.com,89.00,paid\n"
    b" ORD-103 ,carla@example.com,250.00,shipped\n"
)


@pytest.fixture(autouse=True)
def _configure_encryption_env(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """Ensure a valid 32-byte base64 AES-256-GCM key is active for worker tests."""
    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEY", TEST_ENCRYPTION_KEY)
    monkeypatch.setenv("CREDENTIALS_KEY_VERSION", "1")
    _clear_settings_cache()
    yield
    _clear_settings_cache()


def _as_utc(value: datetime) -> datetime:
    """Normalize SQLite naive datetimes and PostgreSQL aware datetimes to UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _create_csv_pipeline(
    db_session: Any,
    *,
    csv_bytes: bytes = SAMPLE_ORDERS_CSV,
    schedule_type: str = "manual",
    schedule_expr: str | None = None,
    next_run_at: datetime | None = None,
    is_active: bool = True,
    expected_schema_json: dict[str, Any] | None = None,
    transform_rules_json: dict[str, Any] | None = None,
) -> tuple[DataSource, Pipeline]:
    """Create a CSV DataSource (with active upload) and a configured Slice 3 Pipeline."""
    suffix = uuid.uuid4().hex[:8]
    source = DataSource(
        id=uuid.uuid4(),
        slug=f"wk-csv-{suffix}",
        name=f"Worker CSV Source {suffix}",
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
            filename="orders.csv",
            content_sha256=hashlib.sha256(csv_bytes).hexdigest(),
            size_bytes=len(csv_bytes),
            row_count=max(len(csv_bytes.decode("utf-8").splitlines()) - 1, 0),
            content_bytes=csv_bytes,
            is_active=True,
        )
    )

    pipeline = Pipeline(
        id=uuid.uuid4(),
        slug=f"wk-pipe-{suffix}",
        name=f"Worker Pipeline {suffix}",
        description="Slice 3 worker test pipeline",
        data_source_id=source.id,
        target_dataset=f"orders_clean_{suffix}",
        expected_schema_json=expected_schema_json
        if expected_schema_json is not None
        else {
            "columns": {
                "order_id": {"type": "str", "nullable": False},
                "amount": {"type": "float", "nullable": False},
            }
        },
        transform_rules_json=transform_rules_json
        if transform_rules_json is not None
        else {
            "trim": ["order_id"],
            "cast": {"amount": "float"},
            "record_key_fields": ["order_id"],
        },
        quality_rules_json={},
        schedule_type=schedule_type,
        schedule_expr=schedule_expr,
        next_run_at=next_run_at,
        is_active=is_active,
        is_demo_seed=False,
    )
    db_session.add(pipeline)
    db_session.commit()
    return source, pipeline


def _enqueue_job(
    db_session: Any,
    pipeline: Pipeline,
    *,
    status: str = "QUEUED",
    priority: int = 0,
    available_at: datetime | None = None,
    attempts: int = 0,
    max_attempts: int = 3,
    leased_by: str | None = None,
    leased_until: datetime | None = None,
    run_status: str = "PENDING",
) -> tuple[PipelineRun, JobQueue]:
    """Create a linked PipelineRun + JobQueue row for worker queue tests."""
    now = datetime.now(UTC)
    run = PipelineRun(
        id=uuid.uuid4(),
        pipeline_id=pipeline.id,
        status=run_status,
        trigger_type="manual",
    )
    db_session.add(run)
    db_session.flush()

    job = JobQueue(
        id=uuid.uuid4(),
        pipeline_run_id=run.id,
        job_type="pipeline_run",
        status=status,
        priority=priority,
        payload_json={"pipeline_id": str(pipeline.id), "run_id": str(run.id)},
        attempts=attempts,
        max_attempts=max_attempts,
        leased_by=leased_by,
        leased_until=leased_until,
        available_at=available_at or now,
    )
    db_session.add(job)
    db_session.commit()
    return run, job


class TestJobQueueClaimAndLeaseRecovery:
    """Verify claim_next_job priority ordering, lease assignment, and stale lease recovery."""

    def test_claim_next_job_returns_none_when_empty_or_only_future_jobs(self, db_session: Any) -> None:
        from app.worker.queue import claim_next_job

        assert claim_next_job(db_session, "worker-a", lease_seconds=60) is None

        _, pipeline = _create_csv_pipeline(db_session)
        _enqueue_job(
            db_session,
            pipeline,
            status="QUEUED",
            available_at=datetime.now(UTC) + timedelta(minutes=10),
        )

        assert claim_next_job(db_session, "worker-a", lease_seconds=60) is None

    def test_claim_next_job_orders_by_priority_desc_then_available_at_asc(self, db_session: Any) -> None:
        from app.worker.queue import claim_next_job

        _, pipeline = _create_csv_pipeline(db_session)
        now = datetime.now(UTC)

        _, low_older = _enqueue_job(
            db_session, pipeline, priority=1, available_at=now - timedelta(minutes=10)
        )
        _, high_newer = _enqueue_job(
            db_session, pipeline, priority=10, available_at=now - timedelta(minutes=2)
        )
        _, high_older = _enqueue_job(
            db_session, pipeline, priority=10, available_at=now - timedelta(minutes=5)
        )

        first = claim_next_job(db_session, "worker-1", lease_seconds=60)
        db_session.commit()
        second = claim_next_job(db_session, "worker-2", lease_seconds=60)
        db_session.commit()
        third = claim_next_job(db_session, "worker-3", lease_seconds=60)
        db_session.commit()
        fourth = claim_next_job(db_session, "worker-4", lease_seconds=60)

        assert first is not None and first.id == high_older.id
        assert first.status == "LEASED"
        assert first.leased_by == "worker-1"
        assert first.leased_until is not None and _as_utc(first.leased_until) > now
        assert first.attempts == 1

        assert second is not None and second.id == high_newer.id
        assert second.leased_by == "worker-2"
        assert second.attempts == 1

        assert third is not None and third.id == low_older.id
        assert third.leased_by == "worker-3"
        assert third.attempts == 1

        assert fourth is None

    def test_claim_next_job_recovers_expired_stale_lease_and_skips_active_lease(
        self, db_session: Any
    ) -> None:
        from app.worker.queue import claim_next_job

        _, pipeline = _create_csv_pipeline(db_session)
        now = datetime.now(UTC)

        # Active lease (not expired) must NOT be stolen
        _, active_leased = _enqueue_job(
            db_session,
            pipeline,
            status="LEASED",
            attempts=1,
            leased_by="worker-alive",
            leased_until=now + timedelta(seconds=120),
            available_at=now - timedelta(minutes=5),
            run_status="RUNNING",
        )
        # Completed and dead jobs must never be claimed
        _enqueue_job(db_session, pipeline, status="COMPLETED", attempts=1, run_status="SUCCESS")
        _enqueue_job(db_session, pipeline, status="DEAD", attempts=3, run_status="FAILED")

        # Stale lease (expired) MUST be recaptured by another worker
        _, stale_leased = _enqueue_job(
            db_session,
            pipeline,
            status="LEASED",
            attempts=1,
            leased_by="worker-crashed",
            leased_until=now - timedelta(seconds=30),
            available_at=now - timedelta(minutes=10),
            run_status="RUNNING",
        )

        claimed = claim_next_job(db_session, "worker-recovery", lease_seconds=60)
        db_session.commit()

        assert claimed is not None
        assert claimed.id == stale_leased.id
        assert claimed.status == "LEASED"
        assert claimed.leased_by == "worker-recovery"
        assert claimed.leased_until is not None and _as_utc(claimed.leased_until) > now
        assert claimed.attempts == 2

        # Next claim must skip the still-active lease
        next_claim = claim_next_job(db_session, "worker-other", lease_seconds=60)
        assert next_claim is None
        db_session.refresh(active_leased)
        assert active_leased.leased_by == "worker-alive"


class TestFailOrRetryJobPolicy:
    """Verify exponential backoff retry for transient errors vs DEAD/FAILED for exhausted/permanent."""

    def test_fail_or_retry_job_requeues_with_exponential_backoff_until_max_attempts(
        self, db_session: Any
    ) -> None:
        from app.worker.queue import claim_next_job, fail_or_retry_job

        _, pipeline = _create_csv_pipeline(db_session)
        run, job = _enqueue_job(db_session, pipeline, max_attempts=3)

        # Attempt 1 transient failure -> QUEUED with backoff
        claimed_1 = claim_next_job(db_session, "worker-1", lease_seconds=60)
        assert claimed_1 is not None and claimed_1.attempts == 1
        t1 = datetime.now(UTC)
        fail_or_retry_job(db_session, claimed_1, "Temporary upstream timeout", permanent=False)
        db_session.commit()

        db_session.refresh(job)
        db_session.refresh(run)
        assert job.status == "QUEUED"
        assert job.leased_by is None
        assert job.leased_until is None
        delay_1 = (_as_utc(job.available_at) - t1).total_seconds()
        assert delay_1 > 0
        assert run.status == "PENDING"

        # Fast-forward availability and fail attempt 2 -> larger exponential backoff
        job.available_at = datetime.now(UTC) - timedelta(seconds=1)
        db_session.commit()
        claimed_2 = claim_next_job(db_session, "worker-1", lease_seconds=60)
        assert claimed_2 is not None and claimed_2.attempts == 2
        t2 = datetime.now(UTC)
        fail_or_retry_job(db_session, claimed_2, "Temporary upstream timeout #2", permanent=False)
        db_session.commit()

        db_session.refresh(job)
        db_session.refresh(run)
        assert job.status == "QUEUED"
        delay_2 = (_as_utc(job.available_at) - t2).total_seconds()
        assert delay_2 > delay_1
        assert run.status == "PENDING"

        # Attempt 3 (exhausts max_attempts=3) -> DEAD + FAILED
        job.available_at = datetime.now(UTC) - timedelta(seconds=1)
        db_session.commit()
        claimed_3 = claim_next_job(db_session, "worker-1", lease_seconds=60)
        assert claimed_3 is not None and claimed_3.attempts == 3
        fail_or_retry_job(db_session, claimed_3, "Final timeout", permanent=False)
        db_session.commit()

        db_session.refresh(job)
        db_session.refresh(run)
        assert job.status == "DEAD"
        assert job.leased_by is None
        assert run.status == "FAILED"
        assert run.finished_at is not None
        assert run.error_summary and "Final timeout" in run.error_summary

    def test_fail_or_retry_job_marks_permanent_failure_dead_immediately(self, db_session: Any) -> None:
        from app.worker.queue import claim_next_job, fail_or_retry_job

        _, pipeline = _create_csv_pipeline(db_session)
        run, job = _enqueue_job(db_session, pipeline, max_attempts=5)

        claimed = claim_next_job(db_session, "worker-1", lease_seconds=60)
        assert claimed is not None and claimed.attempts == 1
        fail_or_retry_job(db_session, claimed, "Schema mismatch: missing column", permanent=True)
        db_session.commit()

        db_session.refresh(job)
        db_session.refresh(run)
        assert job.status == "DEAD"
        assert run.status == "FAILED"
        assert run.finished_at is not None
        assert run.error_summary and "Schema mismatch" in run.error_summary


class TestWorkerExecutorEndToEndAndRetryIdempotency:
    """Verify execute_job end-to-end execution, logs, metrics, and zero-duplicate retry recovery."""

    def test_execute_job_csv_pipeline_end_to_end_persists_records_and_run_logs(self, db_session: Any) -> None:
        from app.worker.executor import execute_job
        from app.worker.queue import claim_next_job

        _, pipeline = _create_csv_pipeline(db_session)
        run, job = _enqueue_job(db_session, pipeline)

        claimed = claim_next_job(db_session, "worker-e2e", lease_seconds=60)
        assert claimed is not None

        execute_job(db_session, claimed, "worker-e2e")
        db_session.commit()

        db_session.refresh(job)
        db_session.refresh(run)
        assert job.status == "COMPLETED"
        assert run.status == "SUCCESS"
        assert run.rows_extracted == 3
        assert run.rows_loaded == 3
        assert run.duration_ms >= 0
        assert run.started_at is not None
        assert run.finished_at is not None
        assert _as_utc(run.finished_at) >= _as_utc(run.started_at)

        raw_rows = list(
            db_session.scalars(
                sa.select(DatasetRawRecord)
                .where(DatasetRawRecord.pipeline_run_id == run.id)
                .order_by(DatasetRawRecord.row_number.asc())
            ).all()
        )
        proc_rows = list(
            db_session.scalars(
                sa.select(DatasetProcessedRecord)
                .where(DatasetProcessedRecord.pipeline_run_id == run.id)
                .order_by(DatasetProcessedRecord.row_number.asc())
            ).all()
        )
        logs = list(db_session.scalars(sa.select(RunLog).where(RunLog.pipeline_run_id == run.id)).all())

        assert [r.row_number for r in raw_rows] == [1, 2, 3]
        assert [p.row_number for p in proc_rows] == [1, 2, 3]
        assert all(p.record_key for p in proc_rows)
        assert [p.payload_json["order_id"] for p in proc_rows] == ["ORD-101", "ORD-102", "ORD-103"]
        assert [p.payload_json["amount"] for p in proc_rows] == pytest.approx([120.5, 89.0, 250.0])
        assert len(logs) >= 1

    def test_execute_job_rest_pipeline_end_to_end_with_mocked_safe_fetch(
        self, db_session: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.engine import connectors
        from app.worker.executor import execute_job
        from app.worker.queue import claim_next_job

        source_id = uuid.uuid4()
        encrypted_blob, key_version = encrypt_credentials({"api_key": "sk-rest-worker-secret"}, source_id)
        source = DataSource(
            id=source_id,
            slug=f"wk-rest-{uuid.uuid4().hex[:8]}",
            name="Worker REST Source",
            source_type="rest",
            config_json={"url": "https://api.example.com/v1/events", "method": "GET"},
            credentials_encrypted=encrypted_blob,
            credentials_key_version=key_version,
            credential_keys_json=["api_key"],
            is_demo_seed=False,
            is_active=True,
        )
        db_session.add(source)
        db_session.flush()

        pipeline = Pipeline(
            id=uuid.uuid4(),
            slug=f"wk-rest-pipe-{uuid.uuid4().hex[:8]}",
            name="Worker REST Pipeline",
            data_source_id=source.id,
            target_dataset=f"events_clean_{uuid.uuid4().hex[:8]}",
            expected_schema_json={"columns": {"event_id": {"type": "str", "nullable": False}}},
            transform_rules_json={"trim": ["event_id"], "record_key_fields": ["event_id"]},
            quality_rules_json={},
            schedule_type="manual",
            is_active=True,
            is_demo_seed=False,
        )
        db_session.add(pipeline)
        db_session.commit()

        payload_bytes = json.dumps(
            [{"event_id": " EV-1 ", "score": 10}, {"event_id": " EV-2 ", "score": 20}]
        ).encode("utf-8")
        monkeypatch.setattr(
            connectors,
            "safe_fetch_rest",
            lambda url, **kwargs: SafeRestResponse(
                url=url,
                final_url=url,
                status_code=200,
                content_type="application/json",
                headers={"content-type": "application/json"},
                content=payload_bytes,
                size_bytes=len(payload_bytes),
                redirect_hops=0,
                resolved_ip="93.184.216.34",
            ),
        )

        run, job = _enqueue_job(db_session, pipeline)
        claimed = claim_next_job(db_session, "worker-rest", lease_seconds=60)
        assert claimed is not None

        execute_job(db_session, claimed, "worker-rest")
        db_session.commit()

        db_session.refresh(job)
        db_session.refresh(run)
        assert job.status == "COMPLETED"
        assert run.status == "SUCCESS"
        assert run.rows_extracted == 2
        assert run.rows_loaded == 2

    def test_execute_job_transient_failure_after_partial_write_retries_cleanly_with_zero_duplicates(
        self, db_session: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.engine import loader
        from app.worker import executor
        from app.worker.queue import claim_next_job

        _, pipeline = _create_csv_pipeline(db_session)
        run, job = _enqueue_job(db_session, pipeline, max_attempts=3)

        real_load_run_records = loader.load_run_records
        call_state = {"calls": 0}

        def _flaky_load_run_records(session: Any, pipeline_run_id: Any, **kwargs: Any) -> dict[str, int]:
            call_state["calls"] += 1
            if call_state["calls"] == 1:
                # Simulate partial write committed/flushed before transient crash on attempt 1
                partial_raw = list(kwargs["raw_records"])[:2]
                partial_proc = list(kwargs["processed_records"])[:1]
                real_load_run_records(
                    session,
                    pipeline_run_id,
                    raw_records=partial_raw,
                    processed_records=partial_proc,
                    batch_size=1,
                    clear_existing=True,
                )
                session.commit()
                raise httpx.TimeoutException("Simulated transient connection drop mid-load")
            return real_load_run_records(session, pipeline_run_id, **kwargs)

        monkeypatch.setattr(loader, "load_run_records", _flaky_load_run_records)
        if hasattr(executor, "load_run_records"):
            monkeypatch.setattr(executor, "load_run_records", _flaky_load_run_records)

        # Attempt 1: claims, partially writes, raises transient error -> re-queued with backoff
        claimed_1 = claim_next_job(db_session, "worker-retry", lease_seconds=60)
        assert claimed_1 is not None and claimed_1.attempts == 1
        executor.execute_job(db_session, claimed_1, "worker-retry")
        db_session.commit()

        db_session.refresh(job)
        db_session.refresh(run)
        assert job.status == "QUEUED"
        assert job.attempts == 1
        assert _as_utc(job.available_at) > datetime.now(UTC) - timedelta(seconds=1)
        assert run.status == "PENDING"

        # Attempt 2: make job immediately eligible again -> succeeds with ZERO duplicate rows
        job.available_at = datetime.now(UTC) - timedelta(seconds=1)
        db_session.commit()

        claimed_2 = claim_next_job(db_session, "worker-retry", lease_seconds=60)
        assert claimed_2 is not None and claimed_2.attempts == 2
        executor.execute_job(db_session, claimed_2, "worker-retry")
        db_session.commit()

        db_session.refresh(job)
        db_session.refresh(run)
        assert job.status == "COMPLETED"
        assert run.status == "SUCCESS"
        assert run.attempt == 2
        assert job.attempts == 2
        assert run.rows_extracted == 3
        assert run.rows_loaded == 3

        raw_rows = list(
            db_session.scalars(
                sa.select(DatasetRawRecord)
                .where(DatasetRawRecord.pipeline_run_id == run.id)
                .order_by(DatasetRawRecord.row_number.asc())
            ).all()
        )
        proc_rows = list(
            db_session.scalars(
                sa.select(DatasetProcessedRecord)
                .where(DatasetProcessedRecord.pipeline_run_id == run.id)
                .order_by(DatasetProcessedRecord.row_number.asc())
            ).all()
        )
        assert len(raw_rows) == 3
        assert [r.row_number for r in raw_rows] == [1, 2, 3]
        assert len(proc_rows) == 3
        assert [p.row_number for p in proc_rows] == [1, 2, 3]

    def test_execute_job_permanent_ssrf_failure_marks_job_dead_and_run_failed(
        self, db_session: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.engine import connectors
        from app.worker.executor import execute_job
        from app.worker.queue import claim_next_job

        source = DataSource(
            id=uuid.uuid4(),
            slug=f"wk-ssrf-{uuid.uuid4().hex[:8]}",
            name="Blocked REST",
            source_type="rest",
            config_json={"url": "https://metadata.evil.example/latest"},
            is_demo_seed=False,
            is_active=True,
        )
        db_session.add(source)
        db_session.flush()

        pipeline = Pipeline(
            id=uuid.uuid4(),
            slug=f"wk-ssrf-pipe-{uuid.uuid4().hex[:8]}",
            name="Blocked REST Pipeline",
            data_source_id=source.id,
            target_dataset=f"blocked_ds_{uuid.uuid4().hex[:8]}",
            expected_schema_json={},
            transform_rules_json={},
            quality_rules_json={},
            schedule_type="manual",
            is_active=True,
            is_demo_seed=False,
        )
        db_session.add(pipeline)
        db_session.commit()

        def _raise_ssrf(url: str, **kwargs: Any) -> SafeRestResponse:
            raise SSRFBlockedError("Blocked private metadata IP")

        monkeypatch.setattr(connectors, "safe_fetch_rest", _raise_ssrf)

        run, job = _enqueue_job(db_session, pipeline, max_attempts=3)
        claimed = claim_next_job(db_session, "worker-ssrf", lease_seconds=60)
        assert claimed is not None

        execute_job(db_session, claimed, "worker-ssrf")
        db_session.commit()

        db_session.refresh(job)
        db_session.refresh(run)
        assert job.status == "DEAD"
        assert run.status == "FAILED"
        assert run.error_summary is not None

        error_logs = list(
            db_session.scalars(
                sa.select(RunLog).where(RunLog.pipeline_run_id == run.id, RunLog.level == "ERROR")
            ).all()
        )
        assert len(error_logs) >= 1

    def test_execute_job_legacy_multi_chunk_detects_schema_drift_on_later_chunk(
        self, db_session: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.worker import executor
        from app.worker.queue import claim_next_job

        expected_schema = {
            "columns": {
                "order_id": {"type": "str", "nullable": False},
                "amount": {"type": "float", "nullable": False},
            }
        }
        _, pipeline = _create_csv_pipeline(
            db_session,
            expected_schema_json=expected_schema,
            transform_rules_json={
                "trim": ["order_id"],
                "cast": {"amount": "float"},
                "record_key_fields": ["order_id"],
            },
        )
        assert pipeline.quality_rules_json == {}

        chunk_0 = pd.DataFrame(
            {"order_id": ["ORD-1", "ORD-2"], "amount": [10.0, 20.0]},
            index=pd.RangeIndex(1, 3, name="row_number"),
        )
        chunk_1 = pd.DataFrame(
            {
                "order_id": ["ORD-3", "ORD-4"],
                "amount": [30.0, 40.0],
                "extra_col": ["unexpected-1", "unexpected-2"],
            },
            index=pd.RangeIndex(3, 5, name="row_number"),
        )
        monkeypatch.setattr(
            executor,
            "extract_source_chunks",
            lambda *args, **kwargs: iter([chunk_0, chunk_1]),
        )

        run, job = _enqueue_job(db_session, pipeline)
        claimed = claim_next_job(db_session, "worker-drift-1", lease_seconds=60)
        assert claimed is not None

        executor.execute_job(db_session, claimed, "worker-drift-1")
        db_session.commit()

        db_session.refresh(job)
        db_session.refresh(run)
        assert job.status == "COMPLETED"
        assert run.status == "SUCCESS"
        assert run.rows_extracted == 4
        assert run.rows_loaded == 4

        report = db_session.scalar(sa.select(QualityReport).where(QualityReport.pipeline_run_id == run.id))
        assert report is not None
        assert report.schema_drift_detected is True
        assert report.schema_drift_details["added_columns"] == ["extra_col"]

        drift_logs = list(
            db_session.scalars(
                sa.select(RunLog).where(
                    RunLog.pipeline_run_id == run.id,
                    RunLog.stage == "schema_drift",
                    RunLog.level == "WARNING",
                )
            ).all()
        )
        assert len(drift_logs) == 1

        drift_incidents = list(
            db_session.scalars(
                sa.select(Incident).where(
                    Incident.pipeline_run_id == run.id,
                    Incident.category == "schema_drift",
                )
            ).all()
        )
        assert len(drift_incidents) == 1

    def test_execute_job_legacy_multi_chunk_deduplicates_schema_drift_preserving_order(
        self, db_session: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.worker import executor
        from app.worker.queue import claim_next_job

        expected_schema = {
            "columns": {
                "order_id": {"type": "str", "nullable": False},
                "amount": {"type": "float", "nullable": False},
            }
        }
        _, pipeline = _create_csv_pipeline(
            db_session,
            expected_schema_json=expected_schema,
            transform_rules_json={
                "trim": ["order_id"],
                "cast": {"amount": "float"},
                "record_key_fields": ["order_id"],
            },
        )
        assert pipeline.quality_rules_json == {}

        chunk_0 = pd.DataFrame(
            {"order_id": ["ORD-1"], "amount": [10.0], "col_a": ["a0"]},
            index=pd.RangeIndex(1, 2, name="row_number"),
        )
        chunk_1 = pd.DataFrame(
            {"order_id": ["ORD-2"], "amount": [20.0], "col_a": ["a1"], "col_b": ["b1"]},
            index=pd.RangeIndex(2, 3, name="row_number"),
        )
        monkeypatch.setattr(
            executor,
            "extract_source_chunks",
            lambda *args, **kwargs: iter([chunk_0, chunk_1]),
        )

        run, job = _enqueue_job(db_session, pipeline)
        claimed = claim_next_job(db_session, "worker-drift-2", lease_seconds=60)
        assert claimed is not None

        executor.execute_job(db_session, claimed, "worker-drift-2")
        db_session.commit()

        report = db_session.scalar(sa.select(QualityReport).where(QualityReport.pipeline_run_id == run.id))
        assert report is not None
        assert report.schema_drift_detected is True
        assert report.schema_drift_details["added_columns"] == ["col_a", "col_b"]

        drift_incidents = list(
            db_session.scalars(
                sa.select(Incident).where(
                    Incident.pipeline_run_id == run.id,
                    Incident.category == "schema_drift",
                )
            ).all()
        )
        assert len(drift_incidents) == 1

    def test_execute_job_legacy_multi_chunk_no_false_positive_on_all_null_typed_column(
        self, db_session: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.engine import schema_drift as schema_drift_module
        from app.worker import executor
        from app.worker.queue import claim_next_job

        expected_schema = {
            "columns": {
                "order_id": {"type": "str", "nullable": False},
                "amount": {"type": "float", "nullable": True},
                "notes": {"type": "str", "nullable": True},
            }
        }
        _, pipeline = _create_csv_pipeline(
            db_session,
            expected_schema_json=expected_schema,
            transform_rules_json={
                "trim": ["order_id", "notes"],
                "cast": {"amount": "float"},
                "record_key_fields": ["order_id"],
            },
        )
        assert pipeline.quality_rules_json == {}

        chunk_0 = pd.DataFrame(
            {"order_id": ["ORD-1", "ORD-2"], "amount": [10.5, 25.0], "notes": ["ok", "paid"]},
            index=pd.RangeIndex(1, 3, name="row_number"),
        )
        chunk_1 = pd.DataFrame(
            {"order_id": ["ORD-3", "ORD-4"], "amount": [None, None], "notes": [None, "   "]},
            index=pd.RangeIndex(3, 5, name="row_number"),
        )
        monkeypatch.setattr(
            executor,
            "extract_source_chunks",
            lambda *args, **kwargs: iter([chunk_0, chunk_1]),
        )

        real_detect = schema_drift_module.detect_schema_drift
        drift_calls: list[pd.DataFrame] = []

        def _spy_detect(df: pd.DataFrame, schema: dict[str, Any] | None) -> Any:
            drift_calls.append(df)
            return real_detect(df, schema)

        monkeypatch.setattr(schema_drift_module, "detect_schema_drift", _spy_detect)
        monkeypatch.setattr(executor, "detect_schema_drift", _spy_detect)

        run, job = _enqueue_job(db_session, pipeline)
        claimed = claim_next_job(db_session, "worker-drift-3", lease_seconds=60)
        assert claimed is not None

        executor.execute_job(db_session, claimed, "worker-drift-3")
        db_session.commit()

        db_session.refresh(job)
        db_session.refresh(run)
        assert job.status == "COMPLETED"
        assert run.status == "SUCCESS"
        assert len(drift_calls) == 2

        report = db_session.scalar(sa.select(QualityReport).where(QualityReport.pipeline_run_id == run.id))
        assert report is not None
        assert report.schema_drift_detected is False
        assert report.schema_drift_details["added_columns"] == []
        assert report.schema_drift_details["missing_columns"] == []
        assert report.schema_drift_details["type_changes"] == []

        drift_incidents = list(
            db_session.scalars(
                sa.select(Incident).where(
                    Incident.pipeline_run_id == run.id,
                    Incident.category == "schema_drift",
                )
            ).all()
        )
        assert drift_incidents == []

    def test_execute_job_legacy_multi_chunk_ignores_empty_columnless_chunk_for_schema_drift(
        self, db_session: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.worker import executor
        from app.worker.queue import claim_next_job

        expected_schema = {
            "columns": {
                "order_id": {"type": "str", "nullable": False, "required": False},
                "amount": {"type": "float", "nullable": False, "required": False},
            }
        }
        _, pipeline = _create_csv_pipeline(
            db_session,
            expected_schema_json=expected_schema,
            transform_rules_json={
                "trim": ["order_id"],
                "cast": {"amount": "float"},
                "record_key_fields": ["order_id"],
            },
        )
        assert pipeline.quality_rules_json == {}

        chunk_0 = pd.DataFrame(
            {"order_id": ["ORD-1", "ORD-2"], "amount": [10.0, 20.0]},
            index=pd.RangeIndex(1, 3, name="row_number"),
        )
        empty_chunk = pd.DataFrame()
        monkeypatch.setattr(
            executor,
            "extract_source_chunks",
            lambda *args, **kwargs: iter([chunk_0, empty_chunk]),
        )

        run, job = _enqueue_job(db_session, pipeline)
        claimed = claim_next_job(db_session, "worker-drift-empty", lease_seconds=60)
        assert claimed is not None

        executor.execute_job(db_session, claimed, "worker-drift-empty")
        db_session.commit()

        db_session.refresh(job)
        db_session.refresh(run)
        assert job.status == "COMPLETED"
        assert run.status == "SUCCESS"
        assert run.rows_extracted == 2
        assert run.rows_loaded == 2

        report = db_session.scalar(sa.select(QualityReport).where(QualityReport.pipeline_run_id == run.id))
        assert report is not None
        assert report.schema_drift_detected is False
        assert report.schema_drift_details["missing_columns"] == []

        drift_incidents = list(
            db_session.scalars(
                sa.select(Incident).where(
                    Incident.pipeline_run_id == run.id,
                    Incident.category == "schema_drift",
                )
            ).all()
        )
        assert drift_incidents == []

    def test_execute_job_legacy_multi_chunk_without_expected_schema_skips_drift_detection(
        self, db_session: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.worker import executor
        from app.worker.queue import claim_next_job

        _, pipeline = _create_csv_pipeline(
            db_session,
            expected_schema_json={},
            transform_rules_json={
                "trim": ["order_id"],
                "cast": {"amount": "float"},
                "record_key_fields": ["order_id"],
            },
        )
        assert pipeline.quality_rules_json == {}
        assert pipeline.expected_schema_json == {}

        chunk_0 = pd.DataFrame(
            {"order_id": ["ORD-1"], "amount": [10.0]},
            index=pd.RangeIndex(1, 2, name="row_number"),
        )
        chunk_1 = pd.DataFrame(
            {"order_id": ["ORD-2"], "amount": [20.0], "extra_col": ["unexpected"]},
            index=pd.RangeIndex(2, 3, name="row_number"),
        )
        monkeypatch.setattr(
            executor,
            "extract_source_chunks",
            lambda *args, **kwargs: iter([chunk_0, chunk_1]),
        )

        real_detect = executor.detect_schema_drift
        call_count = 0

        def _spy_detect(df: pd.DataFrame, schema: dict[str, Any] | None) -> Any:
            nonlocal call_count
            call_count += 1
            return real_detect(df, schema)

        monkeypatch.setattr(executor, "detect_schema_drift", _spy_detect)

        run, job = _enqueue_job(db_session, pipeline)
        claimed = claim_next_job(db_session, "worker-drift-no-schema", lease_seconds=60)
        assert claimed is not None

        executor.execute_job(db_session, claimed, "worker-drift-no-schema")
        db_session.commit()

        db_session.refresh(job)
        db_session.refresh(run)
        assert call_count == 0
        assert job.status == "COMPLETED"
        assert run.status == "SUCCESS"

        report = db_session.scalar(sa.select(QualityReport).where(QualityReport.pipeline_run_id == run.id))
        assert report is not None
        assert report.schema_drift_detected is False
        assert report.schema_drift_details == {
            "detected": False,
            "added_columns": [],
            "missing_columns": [],
            "type_changes": [],
        }

        drift_incidents = list(
            db_session.scalars(
                sa.select(Incident).where(
                    Incident.pipeline_run_id == run.id,
                    Incident.category == "schema_drift",
                )
            ).all()
        )
        assert drift_incidents == []


class TestSchedulerEnqueueDueSchedules:
    """Verify interval/cron due schedule enqueueing, next_run_at advancement, and slot idempotency."""

    def test_enqueue_due_schedules_enqueues_interval_and_cron_and_is_idempotent(
        self, db_session: Any
    ) -> None:
        from app.worker.scheduler import enqueue_due_schedules

        slot_now = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)

        # Due interval pipeline
        _, due_interval = _create_csv_pipeline(
            db_session,
            schedule_type="interval",
            schedule_expr="15m",
            next_run_at=slot_now - timedelta(seconds=5),
            is_active=True,
        )
        # Due cron pipeline
        _, due_cron = _create_csv_pipeline(
            db_session,
            schedule_type="cron",
            schedule_expr="*/30 * * * *",
            next_run_at=slot_now,
            is_active=True,
        )
        # Future scheduled pipeline -> must NOT be enqueued
        _, future_pipe = _create_csv_pipeline(
            db_session,
            schedule_type="interval",
            schedule_expr="1h",
            next_run_at=slot_now + timedelta(minutes=30),
            is_active=True,
        )
        # Manual pipeline -> must NOT be enqueued
        _, manual_pipe = _create_csv_pipeline(
            db_session,
            schedule_type="manual",
            schedule_expr=None,
            next_run_at=None,
            is_active=True,
        )
        # Inactive due pipeline -> must NOT be enqueued
        _, inactive_pipe = _create_csv_pipeline(
            db_session,
            schedule_type="interval",
            schedule_expr="5m",
            next_run_at=slot_now - timedelta(minutes=1),
            is_active=False,
        )

        # First call at slot_now enqueues the 2 due active pipelines
        enqueue_due_schedules(db_session, now=slot_now)
        db_session.commit()

        runs_after_1 = list(db_session.scalars(sa.select(PipelineRun)).all())
        jobs_after_1 = list(db_session.scalars(sa.select(JobQueue)).all())

        assert len(runs_after_1) == 2
        assert len(jobs_after_1) == 2
        enqueued_pipeline_ids = {r.pipeline_id for r in runs_after_1}
        assert enqueued_pipeline_ids == {due_interval.id, due_cron.id}
        assert future_pipe.id not in enqueued_pipeline_ids
        assert manual_pipe.id not in enqueued_pipeline_ids
        assert inactive_pipe.id not in enqueued_pipeline_ids

        for run in runs_after_1:
            assert run.status == "PENDING"
            assert run.trigger_type == "schedule"
            assert run.idempotency_key is not None and len(run.idempotency_key) > 0

        for job in jobs_after_1:
            assert job.status == "QUEUED"

        db_session.refresh(due_interval)
        db_session.refresh(due_cron)
        assert due_interval.next_run_at is not None and _as_utc(due_interval.next_run_at) > slot_now
        assert due_cron.next_run_at is not None and _as_utc(due_cron.next_run_at) > slot_now

        # Second call with the exact same now must NOT duplicate runs or jobs
        enqueue_due_schedules(db_session, now=slot_now)
        db_session.commit()

        assert db_session.scalar(sa.select(sa.func.count(PipelineRun.id))) == 2
        assert db_session.scalar(sa.select(sa.func.count(JobQueue.id))) == 2

        # Even if next_run_at were reset to the same slot, deterministic slot idempotency_key
        # must prevent duplicate run/job creation for that slot!
        due_cron.next_run_at = slot_now
        db_session.commit()

        enqueue_due_schedules(db_session, now=slot_now)
        db_session.commit()

        assert db_session.scalar(sa.select(sa.func.count(PipelineRun.id))) == 2
        assert db_session.scalar(sa.select(sa.func.count(JobQueue.id))) == 2
