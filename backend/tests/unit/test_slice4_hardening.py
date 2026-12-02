"""Hardening unit tests for Slice 4 memory cap, migration 0004 dedup, incident race safety, and metrics."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
import sqlalchemy as sa
from alembic.config import Config as AlembicConfig
from sqlalchemy.exc import IntegrityError

from alembic import command as alembic_command
from app.db.models import DataSource, JobQueue, Pipeline, PipelineRun, RunLog
from app.engine.quality import (
    MAX_UNIQUE_KEYS_CEILING,
    QualityEvaluator,
    QualityMemoryLimitError,
    evaluate_quality,
)
from app.main import _escape_prometheus_label
from app.services.incident_service import create_or_get_incident
from app.worker.executor import execute_job, sanitize_execution_error
from app.worker.queue import claim_next_job
from tests.conftest import _clear_settings_cache, extract_items


class TestQualityUniqueKeysMemoryCap:
    """Verify max_unique_keys caps memory for cross-chunk deduplication and fails safely."""

    def test_max_unique_keys_allows_duplicates_within_cap_and_raises_on_third_distinct_key(
        self,
    ) -> None:
        chunk_1 = pd.DataFrame(
            {"order_id": ["ORD-1", "ORD-2", "ORD-1", "ORD-2"]},
            index=pd.RangeIndex(1, 5, name="row_number"),
        )
        evaluator = QualityEvaluator(
            quality_rules={"unique_keys": ["order_id"], "failure_policy": "quarantine_partial"},
            max_unique_keys=2,
        )

        # Two distinct keys + two repeated duplicates stay within max_unique_keys=2
        res_1 = evaluator.evaluate_chunk(chunk_1)
        assert list(res_1.valid_df.index) == [1, 2]
        assert [entry.row_number for entry in res_1.quarantine_entries] == [3, 4]

        # A 3rd distinct key in chunk 2 must raise QualityMemoryLimitError (subclass of ValueError)
        chunk_2 = pd.DataFrame(
            {"order_id": ["ORD-1", "ORD-3"]},
            index=pd.RangeIndex(5, 7, name="row_number"),
        )
        with pytest.raises(QualityMemoryLimitError, match="max_unique_keys=2"):
            evaluator.evaluate_chunk(chunk_2)

        # Wrapper evaluate_quality honors max_unique_keys as well
        df_over = pd.DataFrame(
            {"order_id": ["A", "B", "C"]},
            index=pd.RangeIndex(1, 4, name="row_number"),
        )
        with pytest.raises(QualityMemoryLimitError):
            evaluate_quality(
                df_over,
                quality_rules={"unique_keys": ["order_id"]},
                max_unique_keys=2,
            )

        # Executor error sanitizer emits a safe structural summary without leaking row data
        error_type, safe_summary = sanitize_execution_error(
            QualityMemoryLimitError("secret-row-value=ORD-3"),
            stage="quality",
        )
        assert error_type == "QualityMemoryLimitError"
        assert "ORD-3" not in safe_summary
        assert "quality" in safe_summary

    @pytest.mark.parametrize(
        "invalid_cap",
        [
            MAX_UNIQUE_KEYS_CEILING + 1,
            500_000,
            0,
            -1,
            True,
            False,
            "100",
            12.5,
        ],
    )
    def test_max_unique_keys_ceiling_rejects_out_of_bounds_and_invalid_types(self, invalid_cap: Any) -> None:
        # Direct argument rejection
        with pytest.raises(ValueError, match="max_unique_keys"):
            QualityEvaluator(
                quality_rules={"unique_keys": ["order_id"]},
                max_unique_keys=invalid_cap,
            )

        # quality_rules dict rejection (even when direct ceiling is also passed)
        with pytest.raises(ValueError, match="max_unique_keys"):
            QualityEvaluator(
                quality_rules={"unique_keys": ["order_id"], "max_unique_keys": invalid_cap},
                max_unique_keys=MAX_UNIQUE_KEYS_CEILING,
            )

        # evaluate_quality wrapper rejection
        df = pd.DataFrame({"order_id": ["ORD-1"]}, index=pd.RangeIndex(1, 2, name="row_number"))
        with pytest.raises(ValueError, match="max_unique_keys"):
            evaluate_quality(
                df,
                quality_rules={"unique_keys": ["order_id"]},
                max_unique_keys=invalid_cap,
            )

    @pytest.mark.parametrize("bad_cap", [100_001, 500_000, 0, -1, True])
    def test_pipelines_api_rejects_invalid_max_unique_keys_with_422(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        bad_cap: Any,
    ) -> None:
        sources = extract_items(seeded_client.get("/api/v1/sources").json())
        assert sources
        source_id = str(sources[0]["id"])

        resp = seeded_client.post(
            "/api/v1/pipelines",
            json={
                "name": f"Invalid Cap Pipeline {bad_cap}",
                "source_id": source_id,
                "target_dataset": "invalid_cap_ds",
                "quality_rules_json": {
                    "unique_keys": ["order_id"],
                    "max_unique_keys": bad_cap,
                },
                "schedule_type": "manual",
            },
            headers=admin_headers,
        )
        assert resp.status_code == 422, (
            f"Expected 422 for max_unique_keys={bad_cap!r}, got {resp.status_code}: {resp.text}"
        )

    def test_executor_marks_tampered_max_unique_keys_over_ceiling_as_permanent_dead(
        self, seeded_db: Any
    ) -> None:
        source = seeded_db.scalar(sa.select(DataSource).where(DataSource.source_type == "csv").limit(1))
        assert source is not None

        pipeline = Pipeline(
            id=uuid.uuid4(),
            slug=f"tampered-cap-{uuid.uuid4().hex[:8]}",
            name="Tampered Max Unique Keys Pipeline",
            data_source_id=source.id,
            target_dataset=f"tampered_cap_{uuid.uuid4().hex[:8]}",
            quality_rules_json={"unique_keys": ["order_id"], "max_unique_keys": 500_000},
            schedule_type="manual",
            is_active=True,
            is_demo_seed=False,
        )
        seeded_db.add(pipeline)
        seeded_db.flush()

        run = PipelineRun(
            id=uuid.uuid4(),
            pipeline_id=pipeline.id,
            status="PENDING",
            trigger_type="manual",
        )
        seeded_db.add(run)
        seeded_db.flush()

        job = JobQueue(
            id=uuid.uuid4(),
            pipeline_run_id=run.id,
            job_type="pipeline_run",
            status="QUEUED",
            priority=5,
            payload_json={},
            attempts=0,
            max_attempts=3,
            available_at=datetime.now(UTC),
        )
        seeded_db.add(job)
        seeded_db.commit()

        claimed = claim_next_job(seeded_db, "worker-cap-tamper", lease_seconds=60)
        assert claimed is not None and claimed.id == job.id
        execute_job(seeded_db, claimed, "worker-cap-tamper")
        seeded_db.commit()

        seeded_db.refresh(run)
        seeded_db.refresh(job)
        assert run.status == "FAILED"
        assert job.status == "DEAD"
        assert job.attempts == 1
        assert "ValueError" in (run.error_summary or "")
        assert "500000" not in (run.error_summary or "")


class TestMigration0004HistoricalIncidentDeduplication:
    """Verify migration 0004 deduplicates colliding historical incidents before creating unique index."""

    def test_upgrade_0003_to_0004_deduplicates_colliding_incidents_preserving_oldest(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        repo_root: Path,
    ) -> None:
        db_file = tmp_path / "mig0004_dedup.db"
        db_url = f"sqlite:///{db_file.as_posix()}"
        monkeypatch.setenv("DATABASE_URL", db_url)
        monkeypatch.setenv("JWT_SECRET_KEY", "slice4-migration-dedup-secret-key-32bytes")
        _clear_settings_cache()

        backend_dir = repo_root / "backend"
        alembic_cfg = AlembicConfig(str(backend_dir / "alembic.ini"))
        alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))
        alembic_cfg.set_main_option("sqlalchemy.url", db_url)

        # 1. Upgrade to revision 0003 (pre-Slice 4 schema without category or uq_incidents_run_category)
        alembic_command.upgrade(alembic_cfg, "0003_slice3_pipelines_queue")

        engine = sa.create_engine(db_url, future=True)
        try:
            source_id = uuid.uuid4().hex
            pipeline_id = uuid.uuid4().hex
            run_id = uuid.uuid4().hex
            inc_oldest_id = "00000000000000000000000000000001"
            inc_newer_id = "00000000000000000000000000000002"
            inc_other_cat_id = "00000000000000000000000000000003"

            t_old = datetime(2026, 11, 1, 10, 0, 0, tzinfo=UTC)
            t_new = t_old + timedelta(minutes=15)

            with engine.begin() as conn:
                conn.execute(
                    sa.text(
                        "INSERT INTO data_sources (id, slug, name, source_type, config_json, "
                        "is_active, is_demo_seed, created_at, updated_at) "
                        "VALUES (:id, 'src-mig', 'Source Mig', 'csv', '{}', 1, 0, :ts, :ts)"
                    ),
                    {"id": source_id, "ts": t_old},
                )
                conn.execute(
                    sa.text(
                        "INSERT INTO pipelines (id, slug, name, data_source_id, target_dataset, "
                        "expected_schema_json, transform_rules_json, quality_rules_json, "
                        "schedule_type, quality_contract_json, transformation_config_json, "
                        "is_active, is_demo_seed, created_at, updated_at) "
                        "VALUES (:id, 'pipe-mig', 'Pipe Mig', :src_id, 'mig_ds', "
                        "'{}', '{}', '{}', 'manual', '{}', '{}', 1, 0, :ts, :ts)"
                    ),
                    {"id": pipeline_id, "src_id": source_id, "ts": t_old},
                )
                conn.execute(
                    sa.text(
                        "INSERT INTO pipeline_runs (id, pipeline_id, status, trigger_type, attempt, "
                        "started_at, duration_ms, rows_extracted, rows_processed, rows_loaded, "
                        "rows_quarantined, created_at) "
                        "VALUES (:id, :pipe_id, 'PARTIAL_SUCCESS', 'manual', 1, :ts, 100, 10, 8, 8, 2, :ts)"
                    ),
                    {"id": run_id, "pipe_id": pipeline_id, "ts": t_old},
                )
                # Two historical incidents on the SAME pipeline_run_id that will BOTH remap to 'data_quality'
                conn.execute(
                    sa.text(
                        "INSERT INTO incidents (id, pipeline_id, pipeline_run_id, title, description, "
                        "severity, status, opened_at, created_at, updated_at) VALUES "
                        "(:id1, :pipe_id, :run_id, 'Pico de quarentena lote 1', 'Primeiro alerta', "
                        "'medium', 'open', :t_old, :t_old, :t_old), "
                        "(:id2, :pipe_id, :run_id, 'Registros rejeitados por e-mail', 'Segundo alerta', "
                        "'high', 'open', :t_new, :t_new, :t_new), "
                        "(:id3, :pipe_id, :run_id, 'Schema drift detectado no lote', 'Drift distinto', "
                        "'high', 'open', :t_new, :t_new, :t_new)"
                    ),
                    {
                        "id1": inc_oldest_id,
                        "id2": inc_newer_id,
                        "id3": inc_other_cat_id,
                        "pipe_id": pipeline_id,
                        "run_id": run_id,
                        "t_old": t_old,
                        "t_new": t_new,
                    },
                )

            # 2. Upgrade to head (0004): must deduplicate colliding rows and create unique index cleanly
            alembic_command.upgrade(alembic_cfg, "head")

            with engine.connect() as conn:
                rows = conn.execute(
                    sa.text("SELECT id, category FROM incidents ORDER BY created_at ASC, id ASC")
                ).all()
                remaining = {str(r[0]): str(r[1]) for r in rows}

                assert inc_oldest_id in remaining and remaining[inc_oldest_id] == "data_quality"
                assert inc_newer_id not in remaining, "Duplicate newer incident must be removed."
                assert inc_other_cat_id in remaining and remaining[inc_other_cat_id] == "schema_drift"

                inspector = sa.inspect(conn)
                idx_names = {idx["name"]: idx for idx in inspector.get_indexes("incidents")}
                assert "uq_incidents_run_category" in idx_names
                assert bool(idx_names["uq_incidents_run_category"]["unique"]) is True

            # 3. Attempting to insert a duplicate (pipeline_run_id, category) must now raise IntegrityError
            with pytest.raises(IntegrityError):
                with engine.begin() as conn:
                    conn.execute(
                        sa.text(
                            "INSERT INTO incidents (id, pipeline_id, pipeline_run_id, category, title, "
                            "description, severity, status, opened_at, created_at, updated_at) "
                            "VALUES (:id, :pipe_id, :run_id, 'data_quality', 'Dup', 'Dup', "
                            "'high', 'open', :ts, :ts, :ts)"
                        ),
                        {"id": uuid.uuid4().hex, "pipe_id": pipeline_id, "run_id": run_id, "ts": t_new},
                    )
        finally:
            engine.dispose()
            _clear_settings_cache()


class TestIncidentServiceConcurrencyResilience:
    """Verify create_or_get_incident recovers from concurrent IntegrityError via savepoint."""

    def test_integrity_error_in_nested_savepoint_preserves_outer_transaction_and_returns_existing(
        self, db_session: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        source = DataSource(
            id=uuid.uuid4(),
            slug=f"inc-race-src-{uuid.uuid4().hex[:8]}",
            name="Incident Race Source",
            source_type="csv",
            config_json={},
            is_demo_seed=False,
            is_active=True,
        )
        db_session.add(source)
        db_session.flush()

        pipeline = Pipeline(
            id=uuid.uuid4(),
            slug=f"inc-race-pipe-{uuid.uuid4().hex[:8]}",
            name="Incident Race Pipeline",
            data_source_id=source.id,
            target_dataset=f"inc_race_{uuid.uuid4().hex[:8]}",
            schedule_type="manual",
            is_active=True,
            is_demo_seed=False,
        )
        db_session.add(pipeline)
        db_session.flush()

        run = PipelineRun(
            id=uuid.uuid4(),
            pipeline_id=pipeline.id,
            status="FAILED",
            trigger_type="manual",
        )
        db_session.add(run)
        db_session.flush()

        existing = create_or_get_incident(
            db_session,
            pipeline_id=pipeline.id,
            pipeline_run_id=run.id,
            category="data_quality",
            severity="high",
            title="Existing quality incident",
            description="Inserted by concurrent worker.",
        )
        db_session.commit()

        # Add an outer-transaction RunLog before the simulated race to prove outer TX is preserved
        outer_log = RunLog(
            pipeline_run_id=run.id,
            level="INFO",
            stage="complete",
            message="Outer transaction marker",
            context_json={},
        )
        db_session.add(outer_log)
        db_session.flush()

        # Force the initial SELECT inside create_or_get_incident to return None (simulating TOCTOU race),
        # so the code proceeds to INSERT inside begin_nested() and hits real IntegrityError on the DB index!
        real_scalar = db_session.scalar
        call_count = {"n": 0}

        def _race_scalar(statement: Any, *args: Any, **kwargs: Any) -> Any:
            call_count["n"] += 1
            if call_count["n"] == 1:
                return None
            return real_scalar(statement, *args, **kwargs)

        monkeypatch.setattr(db_session, "scalar", _race_scalar)

        resolved = create_or_get_incident(
            db_session,
            pipeline_id=pipeline.id,
            pipeline_run_id=run.id,
            category="data_quality",
            severity="high",
            title="Duplicate competing incident",
            description="Should recover via nested savepoint rollback.",
        )
        assert resolved.id == existing.id
        assert call_count["n"] == 2

        # Outer transaction must still be active and commit outer_log cleanly!
        db_session.commit()
        persisted_log = db_session.get(RunLog, outer_log.id)
        assert persisted_log is not None
        assert persisted_log.message == "Outer transaction marker"


class TestPrometheusLabelEscaping:
    """Verify full Prometheus label value escaping for backslash, double-quote, and newlines."""

    def test_escape_prometheus_label_escapes_backslash_quote_and_newlines(self) -> None:
        raw = 'FAIL\\ED "quoted"\nline2\rline3'
        escaped = _escape_prometheus_label(raw)
        assert escaped == 'FAIL\\\\ED \\"quoted\\"\\nline2\\rline3'
        assert "\n" not in escaped
        assert "\r" not in escaped
