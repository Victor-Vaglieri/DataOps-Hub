"""Unit/API tests for Slice 1 /health, /metrics, and FastAPI app factory contracts."""

from __future__ import annotations

import re
import uuid
from collections.abc import Generator
from typing import Any

import pytest

from app.db.models import DataSource, JobQueue, Pipeline, PipelineRun
from tests.conftest import _clear_settings_cache, _find_db_dependencies


class _BrokenSession:
    """Fake SQLAlchemy session that raises OperationalError on any DB operation."""

    def _fail(self, *args: Any, **kwargs: Any) -> Any:
        from sqlalchemy.exc import OperationalError

        raise OperationalError("SELECT 1", {}, ConnectionRefusedError("DB unreachable"))

    execute = _fail
    scalar = _fail
    scalars = _fail
    connection = _fail
    query = _fail
    commit = _fail

    def rollback(self) -> None:
        return None

    def close(self) -> None:
        return None


def _extract_prometheus_values(metrics_text: str, metric_name: str) -> list[float]:
    """Extract numeric sample values for a Prometheus metric name (with optional labels)."""
    pattern = re.compile(
        rf"^{re.escape(metric_name)}(?:\{{[^}}]*\}})?\s+([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*$",
        flags=re.MULTILINE,
    )
    return [float(match.group(1)) for match in pattern.finditer(metrics_text)]


class TestAppEntrypointAndHealth:
    """Verify app.main:app, create_app(), and GET /health contracts."""

    def test_app_module_exposes_app_instance_and_create_app_factory(self, test_env: dict[str, str]) -> None:
        from fastapi import FastAPI

        import app.main as main_module

        assert hasattr(main_module, "app"), "app.main must expose module-level 'app'."
        assert isinstance(main_module.app, FastAPI)
        assert callable(getattr(main_module, "create_app", None)), (
            "app.main must expose callable 'create_app()'."
        )
        created = main_module.create_app()
        assert isinstance(created, FastAPI)

    def test_health_returns_200_and_valid_schema_when_db_is_reachable(self, client: Any) -> None:
        response = client.get("/health")
        assert response.status_code == 200

        payload = response.json()
        assert set(payload.keys()) >= {"status", "database", "worker"}
        assert payload["status"] in {"ok", "degraded"}
        assert payload["database"] == "ok"
        assert payload["worker"] in {"ok", "stale", "unknown"}

    def test_health_returns_503_when_database_is_unreachable(
        self, app: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from fastapi.testclient import TestClient

        def _broken_db() -> Generator[_BrokenSession, None, None]:
            yield _BrokenSession()

        db_deps = _find_db_dependencies(app)
        previous_overrides = dict(app.dependency_overrides)

        try:
            if db_deps:
                for dep in db_deps:
                    app.dependency_overrides[dep] = _broken_db
                test_client = TestClient(app)
                response = test_client.get("/health")
            else:
                monkeypatch.setenv(
                    "DATABASE_URL",
                    "postgresql+psycopg://invalid:invalid@127.0.0.1:1/unreachable?connect_timeout=1",
                )
                _clear_settings_cache()
                from app.main import create_app

                broken_app = create_app()
                test_client = TestClient(broken_app)
                response = test_client.get("/health")
        finally:
            app.dependency_overrides.clear()
            app.dependency_overrides.update(previous_overrides)
            _clear_settings_cache()

        assert response.status_code == 503, (
            f"GET /health must return 503 when DB is unreachable, got {response.status_code}: {response.text}"
        )
        payload = response.json()
        assert payload.get("database") == "error"
        assert payload.get("status") == "degraded"
        assert payload.get("worker") in {"ok", "stale", "unknown"}


class TestPrometheusMetrics:
    """Verify GET /metrics Prometheus exposition format and required Slice 1 gauges/counters."""

    def test_metrics_returns_prometheus_text_plain_with_required_metrics(self, seeded_client: Any) -> None:
        response = seeded_client.get("/metrics")
        assert response.status_code == 200

        content_type = response.headers.get("content-type", "")
        assert content_type.startswith("text/plain"), (
            f"GET /metrics must return text/plain Prometheus format, got '{content_type}'."
        )

        body = response.text
        for metric_name in (
            "dataops_runs_total",
            "dataops_open_incidents",
            "dataops_queue_depth",
        ):
            assert metric_name in body, f"Metric '{metric_name}' missing from /metrics output."
            values = _extract_prometheus_values(body, metric_name)
            assert values, f"Metric '{metric_name}' must emit at least one valid Prometheus numeric sample."

    def test_metrics_reflect_seeded_runs_and_open_incidents(self, seeded_client: Any) -> None:
        response = seeded_client.get("/metrics")
        assert response.status_code == 200
        body = response.text

        runs_values = _extract_prometheus_values(body, "dataops_runs_total")
        open_incidents_values = _extract_prometheus_values(body, "dataops_open_incidents")
        queue_depth_values = _extract_prometheus_values(body, "dataops_queue_depth")

        assert sum(runs_values) > 0, "Seeded DB must report positive dataops_runs_total."
        assert sum(open_incidents_values) >= 1, (
            "Seeded DB must report at least 1 open incident in dataops_open_incidents."
        )
        assert all(v >= 0 for v in queue_depth_values), "dataops_queue_depth must be non-negative."

    def test_metrics_queue_depth_counts_only_queued_and_leased_jobs(
        self, client: Any, db_session: Any
    ) -> None:
        suffix = uuid.uuid4().hex[:8]
        source = DataSource(
            id=uuid.uuid4(),
            slug=f"metrics-src-{suffix}",
            name=f"Metrics Source {suffix}",
            source_type="csv",
            config_json={},
            is_demo_seed=False,
            is_active=True,
        )
        db_session.add(source)
        db_session.flush()

        pipeline = Pipeline(
            id=uuid.uuid4(),
            slug=f"metrics-pipe-{suffix}",
            name=f"Metrics Pipeline {suffix}",
            data_source_id=source.id,
            target_dataset=f"metrics_ds_{suffix}",
            expected_schema_json={},
            transform_rules_json={},
            quality_rules_json={},
            schedule_type="manual",
            is_active=True,
            is_demo_seed=False,
        )
        db_session.add(pipeline)
        db_session.flush()

        for job_status in ("QUEUED", "LEASED", "COMPLETED", "DEAD", "RUNNING", "pending", "locked"):
            run = PipelineRun(
                id=uuid.uuid4(),
                pipeline_id=pipeline.id,
                status="PENDING",
                trigger_type="manual",
            )
            db_session.add(run)
            db_session.flush()
            db_session.add(
                JobQueue(
                    id=uuid.uuid4(),
                    pipeline_run_id=run.id,
                    job_type="pipeline_run",
                    status=job_status,
                    payload_json={"pipeline_id": str(pipeline.id), "run_id": str(run.id)},
                )
            )
        db_session.commit()

        response = client.get("/metrics")
        assert response.status_code == 200
        queue_depth_values = _extract_prometheus_values(response.text, "dataops_queue_depth")
        assert queue_depth_values == [2.0]
