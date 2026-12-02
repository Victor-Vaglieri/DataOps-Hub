"""Integration tests for Slice 4 SQL Time-Series Analytics, JSON/CSV Export, and Enriched Prometheus Metrics.

Approved Slice 4 Analytics, Export & Telemetry Contracts:
- ``GET /api/v1/analytics/timeseries`` (Demo + Admin):
  - Query params: ``from``, ``to``, ``bucket=day|hour``, ``pipeline_id``.
  - Returns SQL-aggregated time-series points containing:
    ``bucket``, ``total_runs``, ``success_count``, ``partial_success_count``, ``failed_count``,
    ``avg_duration_ms``, ``rows_loaded``, ``rows_quarantined``.
  - Rejects invalid ``bucket`` values with ``422``.
- ``GET /api/v1/reports/export`` (Demo + Admin):
  - Query params: ``from``, ``to``, ``pipeline_id``, ``format=json|csv``.
  - ``format=json``: ``200``, ``Content-Type: application/json``, ``Content-Disposition: attachment``,
    body contains ``summary`` and ``runs`` consistent with applied filters.
  - ``format=csv``: ``200``, ``Content-Type: text/csv``, ``Content-Disposition: attachment``,
    valid CSV header and filtered rows, with strict CSV formula injection neutralization for cells
    starting with ``=``, ``+``, ``-``, or ``@``.
  - Rejects invalid ``format`` values with ``422``.
- ``GET /metrics``:
  - Preserves existing metrics (``dataops_runs_total``, ``dataops_open_incidents``, ``dataops_queue_depth``).
  - Adds ``dataops_rows_loaded_total``, ``dataops_rows_quarantined_total``,
    ``dataops_run_duration_seconds_sum``, and ``dataops_run_duration_seconds_count``.
"""

from __future__ import annotations

import csv
import io
import re
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa

from app.db.models import DataSource, Pipeline, PipelineRun
from tests.conftest import extract_items

_DANGEROUS_CSV_PREFIXES = ("=", "+", "-", "@")


def _extract_prometheus_values(metrics_text: str, metric_name: str) -> list[float]:
    """Extract numeric sample values for a Prometheus metric name (with optional labels)."""
    pattern = re.compile(
        rf"^{re.escape(metric_name)}(?:\{{[^}}]*\}})?\s+([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*$",
        flags=re.MULTILINE,
    )
    return [float(match.group(1)) for match in pattern.finditer(metrics_text)]


class TestAnalyticsTimeseriesApi:
    """Verify GET /api/v1/analytics/timeseries SQL aggregation, day/hour buckets, filters, and 422."""

    def test_timeseries_day_bucket_matches_overview_totals_in_demo_and_admin(
        self, seeded_client: Any, admin_headers: dict[str, str]
    ) -> None:
        seeded_client.cookies.clear()
        overview_resp = seeded_client.get("/api/v1/analytics/overview")
        assert overview_resp.status_code == 200
        overview = overview_resp.json()

        ts_demo = seeded_client.get("/api/v1/analytics/timeseries", params={"bucket": "day"})
        assert ts_demo.status_code == 200, ts_demo.text
        points = extract_items(ts_demo.json())
        assert len(points) >= 1

        required_fields = (
            "bucket",
            "total_runs",
            "success_count",
            "partial_success_count",
            "failed_count",
            "avg_duration_ms",
            "rows_loaded",
            "rows_quarantined",
        )
        for point in points:
            for field in required_fields:
                assert field in point, f"Timeseries point missing '{field}': {point}"

        # Chronological ordering & exact SQL reconciliation with overview
        buckets = [str(p["bucket"]) for p in points]
        assert buckets == sorted(buckets), f"Timeseries buckets must be ordered chronologically: {buckets}"
        assert sum(int(p["total_runs"]) for p in points) == overview["total_runs"]
        assert sum(int(p["success_count"]) for p in points) == overview["success_count"]
        assert sum(int(p["partial_success_count"]) for p in points) == overview["partial_success_count"]
        assert sum(int(p["failed_count"]) for p in points) == overview["failed_count"]
        assert sum(int(p["rows_quarantined"]) for p in points) == overview["total_rows_quarantined"]

        # Admin mode also succeeds with identical totals
        ts_admin = seeded_client.get(
            "/api/v1/analytics/timeseries",
            params={"bucket": "day"},
            headers=admin_headers,
        )
        assert ts_admin.status_code == 200
        assert len(extract_items(ts_admin.json())) == len(points)

    def test_timeseries_hour_bucket_and_pipeline_and_date_filters(
        self, seeded_client: Any, seeded_db: Any
    ) -> None:
        pipelines = list(seeded_db.scalars(sa.select(Pipeline).order_by(Pipeline.slug.asc())).all())
        assert len(pipelines) >= 2
        pipe_a, pipe_b = pipelines[0], pipelines[1]

        # Seed isolated runs on 2026-12-01 across two distinct hours for pipe_a and one noise run for pipe_b
        h10_a = datetime(2026, 12, 1, 10, 15, 0, tzinfo=UTC)
        h10_b = datetime(2026, 12, 1, 10, 45, 0, tzinfo=UTC)
        h11_a = datetime(2026, 12, 1, 11, 20, 0, tzinfo=UTC)

        seeded_db.add_all(
            [
                PipelineRun(
                    id=uuid.uuid4(),
                    pipeline_id=pipe_a.id,
                    status="SUCCESS",
                    trigger_type="manual",
                    started_at=h10_a,
                    finished_at=h10_a,
                    duration_ms=1000,
                    rows_extracted=100,
                    rows_processed=100,
                    rows_loaded=100,
                    rows_quarantined=0,
                ),
                PipelineRun(
                    id=uuid.uuid4(),
                    pipeline_id=pipe_a.id,
                    status="PARTIAL_SUCCESS",
                    trigger_type="manual",
                    started_at=h10_b,
                    finished_at=h10_b,
                    duration_ms=2000,
                    rows_extracted=50,
                    rows_processed=45,
                    rows_loaded=45,
                    rows_quarantined=5,
                ),
                PipelineRun(
                    id=uuid.uuid4(),
                    pipeline_id=pipe_a.id,
                    status="FAILED",
                    trigger_type="manual",
                    started_at=h11_a,
                    finished_at=h11_a,
                    duration_ms=500,
                    rows_extracted=30,
                    rows_processed=0,
                    rows_loaded=0,
                    rows_quarantined=30,
                ),
                # Noise run on pipe_b inside the same hour window (must be excluded by pipeline_id filter)
                PipelineRun(
                    id=uuid.uuid4(),
                    pipeline_id=pipe_b.id,
                    status="SUCCESS",
                    trigger_type="manual",
                    started_at=h10_a,
                    finished_at=h10_a,
                    duration_ms=9999,
                    rows_extracted=999,
                    rows_processed=999,
                    rows_loaded=999,
                    rows_quarantined=0,
                ),
            ]
        )
        seeded_db.commit()

        resp = seeded_client.get(
            "/api/v1/analytics/timeseries",
            params={
                "bucket": "hour",
                "pipeline_id": str(pipe_a.id),
                "from": "2026-12-01T00:00:00Z",
                "to": "2026-12-01T23:59:59Z",
            },
        )
        assert resp.status_code == 200, resp.text
        points = extract_items(resp.json())
        assert len(points) == 2, f"Expected 2 hourly buckets (10:00 and 11:00), got: {points}"

        p10, p11 = points[0], points[1]
        assert "2026-12-01" in str(p10["bucket"]) and "10" in str(p10["bucket"])
        assert p10["total_runs"] == 2
        assert p10["success_count"] == 1
        assert p10["partial_success_count"] == 1
        assert p10["failed_count"] == 0
        assert p10["avg_duration_ms"] == pytest.approx(1500.0)
        assert p10["rows_loaded"] == 145
        assert p10["rows_quarantined"] == 5

        assert "2026-12-01" in str(p11["bucket"]) and "11" in str(p11["bucket"])
        assert p11["total_runs"] == 1
        assert p11["success_count"] == 0
        assert p11["partial_success_count"] == 0
        assert p11["failed_count"] == 1
        assert p11["avg_duration_ms"] == pytest.approx(500.0)
        assert p11["rows_loaded"] == 0
        assert p11["rows_quarantined"] == 30

        # Empty future window returns 0 points
        empty_resp = seeded_client.get(
            "/api/v1/analytics/timeseries",
            params={
                "bucket": "day",
                "from": "2099-01-01T00:00:00Z",
                "to": "2099-12-31T23:59:59Z",
            },
        )
        assert empty_resp.status_code == 200
        assert extract_items(empty_resp.json()) == []

    @pytest.mark.parametrize("bad_bucket", ["week", "minute", "month", "invalid"])
    def test_timeseries_rejects_invalid_bucket_with_422(self, seeded_client: Any, bad_bucket: str) -> None:
        resp = seeded_client.get("/api/v1/analytics/timeseries", params={"bucket": bad_bucket})
        assert resp.status_code == 422, (
            f"Expected 422 for invalid bucket={bad_bucket!r}, got {resp.status_code}: {resp.text}"
        )


class TestReportsExportApi:
    """Verify GET /api/v1/reports/export for JSON, CSV, filters, attachment headers, and formula safety."""

    def test_export_json_returns_attachment_with_summary_and_filtered_runs(
        self, seeded_client: Any, seeded_db: Any, admin_headers: dict[str, str]
    ) -> None:
        pipeline = seeded_db.scalar(sa.select(Pipeline).order_by(Pipeline.slug.asc()).limit(1))
        assert pipeline is not None
        expected_run_count = int(
            seeded_db.scalar(
                sa.select(sa.func.count(PipelineRun.id)).where(PipelineRun.pipeline_id == pipeline.id)
            )
            or 0
        )
        assert expected_run_count >= 1

        seeded_client.cookies.clear()
        resp = seeded_client.get(
            "/api/v1/reports/export",
            params={"format": "json", "pipeline_id": str(pipeline.id)},
        )
        assert resp.status_code == 200, resp.text
        assert resp.headers.get("content-type", "").lower().startswith("application/json")
        disposition = resp.headers.get("content-disposition", "").lower()
        assert "attachment" in disposition, f"Missing attachment disposition: {disposition!r}"

        payload = resp.json()
        assert isinstance(payload.get("summary"), dict), f"Export JSON missing 'summary': {payload}"
        assert isinstance(payload.get("runs"), list), f"Export JSON missing 'runs': {payload}"
        assert len(payload["runs"]) == expected_run_count
        assert payload["summary"].get("total_runs") == expected_run_count
        assert all(str(run["pipeline_id"]) == str(pipeline.id) for run in payload["runs"])

        # Admin mode also succeeds with date filter
        resp_admin = seeded_client.get(
            "/api/v1/reports/export",
            params={
                "format": "json",
                "from": "2099-01-01T00:00:00Z",
                "to": "2099-12-31T23:59:59Z",
            },
            headers=admin_headers,
        )
        assert resp_admin.status_code == 200
        assert resp_admin.json()["runs"] == []
        assert resp_admin.json()["summary"]["total_runs"] == 0

    def test_export_csv_returns_attachment_with_valid_header_and_filtered_rows(
        self, seeded_client: Any, seeded_db: Any
    ) -> None:
        pipeline = seeded_db.scalar(sa.select(Pipeline).order_by(Pipeline.slug.asc()).limit(1))
        assert pipeline is not None
        expected_run_count = int(
            seeded_db.scalar(
                sa.select(sa.func.count(PipelineRun.id)).where(PipelineRun.pipeline_id == pipeline.id)
            )
            or 0
        )

        seeded_client.cookies.clear()
        resp = seeded_client.get(
            "/api/v1/reports/export",
            params={"format": "csv", "pipeline_id": str(pipeline.id)},
        )
        assert resp.status_code == 200, resp.text
        assert resp.headers.get("content-type", "").lower().startswith("text/csv")
        disposition = resp.headers.get("content-disposition", "").lower()
        assert "attachment" in disposition, f"Missing attachment disposition: {disposition!r}"

        reader = csv.DictReader(io.StringIO(resp.text))
        assert reader.fieldnames is not None and len(reader.fieldnames) >= 5
        rows = list(reader)
        assert len(rows) == expected_run_count
        assert all(row.get("pipeline_id") == str(pipeline.id) for row in rows)

    def test_export_csv_neutralizes_csv_formula_injection_prefixes(
        self, seeded_client: Any, seeded_db: Any
    ) -> None:
        source = seeded_db.scalar(sa.select(DataSource).limit(1))
        assert source is not None

        # Create pipeline and runs whose text fields begin with all four dangerous formula prefixes
        formula_pipe = Pipeline(
            id=uuid.uuid4(),
            slug=f"formula-pipe-{uuid.uuid4().hex[:8]}",
            name="=CMD|' /C calc'!A0",
            description="Formula injection test pipeline",
            data_source_id=source.id,
            target_dataset="formula_export_ds",
            schedule_type="manual",
            is_active=True,
            is_demo_seed=False,
        )
        seeded_db.add(formula_pipe)
        seeded_db.flush()

        dangerous_summaries = [
            "=SUM(A1:A2)",
            "+2+3+cmd|' /C calc'!A0",
            "-1+1|cmd|' /C calc'!A0",
            "@SUM(1+1)*cmd|' /C calc'!A0",
        ]
        run_time = datetime(2026, 12, 1, 14, 0, 0, tzinfo=UTC)
        for summary_payload in dangerous_summaries:
            seeded_db.add(
                PipelineRun(
                    id=uuid.uuid4(),
                    pipeline_id=formula_pipe.id,
                    status="FAILED",
                    trigger_type="manual",
                    started_at=run_time,
                    finished_at=run_time,
                    duration_ms=100,
                    rows_extracted=5,
                    rows_processed=0,
                    rows_loaded=0,
                    rows_quarantined=5,
                    error_summary=summary_payload,
                )
            )
        seeded_db.commit()

        resp = seeded_client.get(
            "/api/v1/reports/export",
            params={"format": "csv", "pipeline_id": str(formula_pipe.id)},
        )
        assert resp.status_code == 200, resp.text

        reader = csv.DictReader(io.StringIO(resp.text))
        rows = list(reader)
        assert len(rows) == len(dangerous_summaries)

        # Every exported cell must NEVER start directly with =, +, -, or @
        for row in rows:
            for col_name, cell_val in row.items():
                if cell_val is None or cell_val == "":
                    continue
                assert not cell_val.startswith(_DANGEROUS_CSV_PREFIXES), (
                    f"CSV formula injection NOT neutralized in column '{col_name}': {cell_val!r}"
                )

        # Confirm the original text content was preserved behind neutralization (not silently deleted)
        exported_text = resp.text
        assert "SUM(A1:A2)" in exported_text
        assert "CMD|" in exported_text

    @pytest.mark.parametrize("bad_format", ["xml", "xlsx", "pdf", "yaml"])
    def test_export_rejects_invalid_format_with_422(self, seeded_client: Any, bad_format: str) -> None:
        resp = seeded_client.get("/api/v1/reports/export", params={"format": bad_format})
        assert resp.status_code == 422, (
            f"Expected 422 for invalid export format={bad_format!r}, got {resp.status_code}: {resp.text}"
        )


class TestEnrichedPrometheusMetrics:
    """Verify Slice 4 enriched Prometheus metrics on GET /metrics alongside existing Slice 1-3 metrics."""

    def test_metrics_emits_rows_loaded_rows_quarantined_and_run_duration_aggregates(
        self, seeded_client: Any, seeded_db: Any
    ) -> None:
        resp = seeded_client.get("/metrics")
        assert resp.status_code == 200
        body = resp.text

        # Existing metrics remain intact
        for existing_metric in (
            "dataops_runs_total",
            "dataops_open_incidents",
            "dataops_queue_depth",
        ):
            assert _extract_prometheus_values(body, existing_metric), (
                f"Existing metric '{existing_metric}' missing from /metrics."
            )

        # New Slice 4 metrics must be emitted with valid HELP/TYPE/samples
        new_metrics = (
            "dataops_rows_loaded_total",
            "dataops_rows_quarantined_total",
            "dataops_run_duration_seconds_sum",
            "dataops_run_duration_seconds_count",
        )
        for metric_name in new_metrics:
            values = _extract_prometheus_values(body, metric_name)
            assert values, f"Slice 4 metric '{metric_name}' missing or invalid in /metrics:\n{body}"

        expected_loaded = int(
            seeded_db.scalar(sa.select(sa.func.coalesce(sa.func.sum(PipelineRun.rows_loaded), 0))) or 0
        )
        expected_quarantined = int(
            seeded_db.scalar(sa.select(sa.func.coalesce(sa.func.sum(PipelineRun.rows_quarantined), 0))) or 0
        )
        expected_duration_seconds = (
            float(seeded_db.scalar(sa.select(sa.func.coalesce(sa.func.sum(PipelineRun.duration_ms), 0))) or 0)
            / 1000.0
        )
        expected_count = int(seeded_db.scalar(sa.select(sa.func.count(PipelineRun.id))) or 0)

        assert sum(_extract_prometheus_values(body, "dataops_rows_loaded_total")) == pytest.approx(
            expected_loaded
        )
        assert sum(_extract_prometheus_values(body, "dataops_rows_quarantined_total")) == pytest.approx(
            expected_quarantined
        )
        assert sum(_extract_prometheus_values(body, "dataops_run_duration_seconds_sum")) == pytest.approx(
            expected_duration_seconds, rel=1e-3, abs=1e-3
        )
        assert sum(_extract_prometheus_values(body, "dataops_run_duration_seconds_count")) == pytest.approx(
            expected_count
        )

        # Adding a new run updates the exported metrics dynamically
        pipeline = seeded_db.scalar(sa.select(Pipeline).limit(1))
        assert pipeline is not None
        now = datetime.now(UTC)
        seeded_db.add(
            PipelineRun(
                id=uuid.uuid4(),
                pipeline_id=pipeline.id,
                status="PARTIAL_SUCCESS",
                trigger_type="manual",
                started_at=now,
                finished_at=now,
                duration_ms=2500,
                rows_extracted=50,
                rows_processed=40,
                rows_loaded=40,
                rows_quarantined=10,
            )
        )
        seeded_db.commit()

        after_body = seeded_client.get("/metrics").text
        assert sum(_extract_prometheus_values(after_body, "dataops_rows_loaded_total")) == pytest.approx(
            expected_loaded + 40
        )
        assert sum(_extract_prometheus_values(after_body, "dataops_rows_quarantined_total")) == pytest.approx(
            expected_quarantined + 10
        )
        assert sum(
            _extract_prometheus_values(after_body, "dataops_run_duration_seconds_sum")
        ) == pytest.approx(expected_duration_seconds + 2.5, rel=1e-3, abs=1e-3)
        assert sum(
            _extract_prometheus_values(after_body, "dataops_run_duration_seconds_count")
        ) == pytest.approx(expected_count + 1)
