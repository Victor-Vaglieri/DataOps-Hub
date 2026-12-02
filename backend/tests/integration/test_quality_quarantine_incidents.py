"""Integration tests for Slice 4 Quality Execution, Quarantine, Run Observability, and Incidents RBAC.

Approved Slice 4 Worker & API Contracts:
- Worker execution with ``examples/orders_with_errors.csv`` and ``examples/orders_valid.csv``:
  - ``quarantine_partial`` -> ``PARTIAL_SUCCESS`` (``job.status == "COMPLETED"``), valid rows loaded into
    ``dataset_processed_records``, invalid rows stored in ``quarantine_records`` with ``row_number``
    traceable to ``dataset_raw_records``, ``quality_reports`` persisted, ``run_logs`` recorded,
    and automatic idempotent incident(s) created in ``incidents``.
  - ``fail_on_error`` or ``error_ratio > max_error_ratio`` -> ``FAILED`` (``job.status == "DEAD"``,
    permanent quality failure without retries), 0 rows in ``dataset_processed_records``, while
    ``quality_reports`` and ``quarantine_records`` are preserved for diagnosis.
  - Zero violations -> ``SUCCESS``, ``rows_quarantined == 0``, no incident created.
- Automatic incidents are idempotent by ``(pipeline_run_id, category)``.
- Run observability endpoints (Demo + Admin, 404 on unknown run_id):
  - ``GET /api/v1/runs/{run_id}`` (includes ``schema_drift_detected``, ``quality_report``, ``incidents``)
  - ``GET /api/v1/runs/{run_id}/logs`` (filterable by ``level``, paginated ``limit``/``offset``)
  - ``GET /api/v1/runs/{run_id}/quality`` (full quality report + drift details + ``rule_results_json``)
  - ``GET /api/v1/runs/{run_id}/quarantine`` (paginated ``limit``/``offset``, filter ``rule_type``, ``total``)
- Incidents endpoints:
  - ``GET /api/v1/incidents`` (Demo + Admin; filters ``status``, ``severity``, ``pipeline_id``, ``category``,
    pagination ``limit``/``offset``)
  - ``GET /api/v1/incidents/{id}`` (Demo + Admin; 404 if missing)
  - ``PATCH /api/v1/incidents/{id}`` (Admin-only: 401 unauthenticated, 403 viewer; transitions
    ``acknowledged`` / ``resolved`` / ``open``, populating ``resolved_at`` + ``resolved_by`` on resolve
    and clearing both on reopen).
"""

from __future__ import annotations

import base64
import uuid
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from app.db.models import (
    DatasetProcessedRecord,
    DatasetRawRecord,
    Incident,
    JobQueue,
    PipelineRun,
    QualityReport,
    QuarantineRecord,
    RunLog,
    User,
)
from tests.conftest import _clear_settings_cache, extract_items

TEST_ENCRYPTION_KEY = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode("ascii")

ORDERS_CORE_5_SCHEMA: dict[str, Any] = {
    "columns": {
        "order_id": {"type": "str", "nullable": False, "required": True},
        "customer_email": {"type": "str", "nullable": False, "required": True},
        "amount": {"type": "float", "nullable": False, "required": True},
        "currency": {"type": "str", "nullable": False, "required": True},
        "status": {"type": "str", "nullable": False, "required": True},
    }
}

ORDERS_FULL_6_SCHEMA: dict[str, Any] = {
    "columns": {
        "order_id": {"type": "str", "nullable": False, "required": True},
        "customer_email": {"type": "str", "nullable": False, "required": True},
        "amount": {"type": "float", "nullable": False, "required": True},
        "currency": {"type": "str", "nullable": False, "required": True},
        "status": {"type": "str", "nullable": False, "required": True},
        "order_date": {"type": "datetime", "nullable": False, "required": True},
    }
}


def _orders_quality_rules(
    *,
    failure_policy: str = "quarantine_partial",
    max_error_ratio: float = 1.0,
) -> dict[str, Any]:
    return {
        "not_null": ["order_id", "customer_email", "amount", "currency", "status", "order_date"],
        "unique_keys": ["order_id"],
        "formats": {
            "customer_email": "email",
            "order_date": "datetime",
        },
        "consistency": [
            {"column": "amount", "op": "gt", "value": 0},
            {"column": "currency", "op": "allowed_values", "values": ["BRL", "USD", "EUR"]},
            {
                "column": "status",
                "op": "allowed_values",
                "values": ["paid", "shipped", "delivered"],
            },
        ],
        "failure_policy": failure_policy,
        "max_error_ratio": max_error_ratio,
    }


@pytest.fixture(autouse=True)
def _configure_slice4_env(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """Ensure valid encryption key settings for Slice 4 integration tests."""
    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEY", TEST_ENCRYPTION_KEY)
    monkeypatch.setenv("CREDENTIALS_KEY_VERSION", "1")
    _clear_settings_cache()
    yield
    _clear_settings_cache()


@pytest.fixture()
def viewer_headers(seeded_db: Any) -> dict[str, str]:
    """Create a non-admin viewer account and return Bearer headers for 403 RBAC checks."""
    from app.core.security import create_access_token, hash_password

    viewer_email = "viewer-slice4@dataopshub.local"
    viewer = seeded_db.scalar(sa.select(User).where(User.email == viewer_email))
    if viewer is None:
        viewer = User(
            email=viewer_email,
            password_hash=hash_password("ViewerPass#2026!"),
            full_name="Slice 4 Viewer",
            role="viewer",
            is_active=True,
        )
        seeded_db.add(viewer)
        seeded_db.commit()

    token = create_access_token({"sub": viewer_email, "role": "viewer"})
    return {"Authorization": f"Bearer {token}"}


def _create_csv_pipeline_and_trigger(
    seeded_client: Any,
    admin_headers: dict[str, str],
    *,
    csv_filename: str,
    csv_bytes: bytes,
    name: str,
    target_dataset: str,
    expected_schema_json: dict[str, Any],
    quality_rules_json: dict[str, Any],
    transform_rules_json: dict[str, Any] | None = None,
) -> tuple[str, str, str]:
    """Create CSV source, upload bytes, create pipeline, trigger run; return (pipeline_id, run_id, job_id)."""
    src_resp = seeded_client.post(
        "/api/v1/sources",
        json={
            "name": f"Source {name}",
            "source_type": "csv",
            "config": {"delimiter": ",", "encoding": "utf-8"},
        },
        headers=admin_headers,
    )
    assert src_resp.status_code == 201, src_resp.text
    source_id = src_resp.json()["id"]

    up_resp = seeded_client.post(
        f"/api/v1/sources/{source_id}/upload-csv",
        files={"file": (csv_filename, csv_bytes, "text/csv")},
        headers=admin_headers,
    )
    assert up_resp.status_code == 201, up_resp.text

    pipe_resp = seeded_client.post(
        "/api/v1/pipelines",
        json={
            "name": name,
            "description": "Slice 4 quality integration pipeline",
            "source_id": source_id,
            "target_dataset": target_dataset,
            "expected_schema_json": expected_schema_json,
            "transform_rules_json": transform_rules_json or {"record_key_fields": ["order_id"]},
            "quality_rules_json": quality_rules_json,
            "schedule_type": "manual",
            "is_active": True,
        },
        headers=admin_headers,
    )
    assert pipe_resp.status_code == 201, pipe_resp.text
    pipeline_id = pipe_resp.json()["id"]

    trig_resp = seeded_client.post(
        f"/api/v1/pipelines/{pipeline_id}/trigger",
        headers=admin_headers,
    )
    assert trig_resp.status_code == 202, trig_resp.text
    trig_data = trig_resp.json()
    return pipeline_id, str(trig_data["run_id"]), str(trig_data["job_id"])


class TestWorkerQualityQuarantineAndRunEndpoints:
    """Verify real worker execution with reference CSV datasets and /api/v1/runs/{run_id}/* endpoints."""

    def test_worker_orders_with_errors_quarantine_partial_drift_traceability_and_run_apis(
        self,
        seeded_client: Any,
        seeded_db: Any,
        admin_headers: dict[str, str],
        repo_root: Path,
    ) -> None:
        from app.worker.executor import execute_job
        from app.worker.queue import claim_next_job

        csv_bytes = (repo_root / "examples" / "orders_with_errors.csv").read_bytes()
        _pipeline_id, run_id, job_id = _create_csv_pipeline_and_trigger(
            seeded_client,
            admin_headers,
            csv_filename="orders_with_errors.csv",
            csv_bytes=csv_bytes,
            name="Orders Errors Quarantine Partial",
            target_dataset="orders_errors_partial_ds",
            # Omitting 'order_date' makes it an unexpected added column (real schema drift)
            expected_schema_json=ORDERS_CORE_5_SCHEMA,
            quality_rules_json=_orders_quality_rules(failure_policy="quarantine_partial"),
        )

        claimed = claim_next_job(seeded_db, "worker-slice4-partial", lease_seconds=60)
        assert claimed is not None and str(claimed.id) == job_id

        # Execute with chunksize=3 to exercise cross-chunk duplicate detection (row 1 vs row 9)
        execute_job(seeded_db, claimed, "worker-slice4-partial", chunksize=3)
        seeded_db.commit()

        run_uuid = uuid.UUID(run_id)
        run_row = seeded_db.get(PipelineRun, run_uuid)
        job_row = seeded_db.get(JobQueue, uuid.UUID(job_id))
        assert run_row is not None and job_row is not None
        assert run_row.status == "PARTIAL_SUCCESS"
        assert job_row.status == "COMPLETED"
        assert run_row.rows_extracted == 10
        assert run_row.rows_loaded == 2
        assert run_row.rows_quarantined == 8

        # Raw records vs processed records vs quarantine records traceability
        raw_rows = list(
            seeded_db.scalars(
                sa.select(DatasetRawRecord)
                .where(DatasetRawRecord.pipeline_run_id == run_uuid)
                .order_by(DatasetRawRecord.row_number.asc())
            ).all()
        )
        proc_rows = list(
            seeded_db.scalars(
                sa.select(DatasetProcessedRecord)
                .where(DatasetProcessedRecord.pipeline_run_id == run_uuid)
                .order_by(DatasetProcessedRecord.row_number.asc())
            ).all()
        )
        quarantine_rows = list(
            seeded_db.scalars(
                sa.select(QuarantineRecord)
                .where(QuarantineRecord.pipeline_run_id == run_uuid)
                .order_by(QuarantineRecord.row_number.asc())
            ).all()
        )
        quality_row = seeded_db.scalar(
            sa.select(QualityReport).where(QualityReport.pipeline_run_id == run_uuid)
        )
        run_log_rows = list(
            seeded_db.scalars(sa.select(RunLog).where(RunLog.pipeline_run_id == run_uuid)).all()
        )
        run_incidents = list(
            seeded_db.scalars(sa.select(Incident).where(Incident.pipeline_run_id == run_uuid)).all()
        )

        assert len(raw_rows) == 10
        assert [r.row_number for r in proc_rows] == [1, 10]
        assert len(quarantine_rows) >= 8
        assert quality_row is not None
        assert len(run_log_rows) >= 2
        assert len(run_incidents) >= 1
        assert all(inc.status == "open" for inc in run_incidents)

        raw_by_row = {r.row_number: dict(r.payload_json or {}) for r in raw_rows}
        for q_row in quarantine_rows:
            assert q_row.row_number in raw_by_row, (
                f"Quarantine row_number={q_row.row_number} not traceable to dataset_raw_records!"
            )

        # 1. GET /api/v1/runs/{run_id} (Demo + Admin consolidated detail)
        seeded_client.cookies.clear()
        detail_demo = seeded_client.get(f"/api/v1/runs/{run_id}")
        assert detail_demo.status_code == 200, detail_demo.text
        detail = detail_demo.json()
        for field in (
            "id",
            "pipeline_id",
            "status",
            "rows_extracted",
            "rows_loaded",
            "rows_quarantined",
            "schema_drift_detected",
            "duration_ms",
            "error_summary",
            "quality_report",
            "incidents",
        ):
            assert field in detail, f"GET /api/v1/runs/{{id}} missing field '{field}': {sorted(detail)}"

        assert detail["status"] == "PARTIAL_SUCCESS"
        assert detail["rows_extracted"] == 10
        assert detail["rows_loaded"] == 2
        assert detail["rows_quarantined"] == 8
        assert detail["schema_drift_detected"] is True
        assert isinstance(detail["quality_report"], dict)
        assert detail["quality_report"]["total_rows"] == 10
        assert detail["quality_report"]["valid_rows"] == 2
        assert detail["quality_report"]["invalid_rows"] == 8
        assert isinstance(detail["incidents"], list) and len(detail["incidents"]) >= 1

        detail_admin = seeded_client.get(f"/api/v1/runs/{run_id}", headers=admin_headers)
        assert detail_admin.status_code == 200
        assert detail_admin.json()["id"] == run_id

        # 2. GET /api/v1/runs/{run_id}/quality (Demo + Admin full report)
        quality_resp = seeded_client.get(f"/api/v1/runs/{run_id}/quality")
        assert quality_resp.status_code == 200, quality_resp.text
        q_data = quality_resp.json()
        for field in (
            "total_rows",
            "valid_rows",
            "invalid_rows",
            "duplicate_rows",
            "null_violations",
            "type_violations",
            "consistency_violations",
            "schema_drift_detected",
            "schema_drift_details",
            "rule_results_json",
        ):
            assert field in q_data, f"GET /api/v1/runs/{{id}}/quality missing field '{field}'"

        assert q_data["total_rows"] == 10
        assert q_data["valid_rows"] == 2
        assert q_data["invalid_rows"] == 8
        assert q_data["duplicate_rows"] >= 1
        assert q_data["null_violations"] >= 1
        assert q_data["type_violations"] >= 2
        assert q_data["consistency_violations"] >= 3
        assert q_data["schema_drift_detected"] is True
        assert "order_date" in q_data["schema_drift_details"].get("added_columns", [])
        assert isinstance(q_data["rule_results_json"], dict)

        # 3. GET /api/v1/runs/{run_id}/quarantine (pagination + rule_type filter + raw traceability)
        q_page1 = seeded_client.get(
            f"/api/v1/runs/{run_id}/quarantine",
            params={"limit": 3, "offset": 0},
        )
        assert q_page1.status_code == 200, q_page1.text
        qp1 = q_page1.json()
        assert qp1["total"] >= 8
        assert len(qp1["items"]) == 3
        for item in qp1["items"]:
            for field in ("row_number", "column_name", "rule_type", "reason", "raw_snapshot"):
                assert field in item, f"Quarantine item missing '{field}': {item}"
            row_num = item["row_number"]
            assert row_num in raw_by_row
            assert item["raw_snapshot"].get("order_id") == raw_by_row[row_num].get("order_id")

        q_page2 = seeded_client.get(
            f"/api/v1/runs/{run_id}/quarantine",
            params={"limit": 3, "offset": 3},
            headers=admin_headers,
        )
        assert q_page2.status_code == 200
        assert len(q_page2.json()["items"]) == 3
        assert {i["row_number"] for i in qp1["items"]}.isdisjoint(
            {i["row_number"] for i in q_page2.json()["items"]}
        )

        q_dup = seeded_client.get(
            f"/api/v1/runs/{run_id}/quarantine",
            params={"rule_type": "duplicate"},
        )
        assert q_dup.status_code == 200
        dup_items = q_dup.json()["items"]
        assert len(dup_items) >= 1
        assert all(item["rule_type"] == "duplicate" for item in dup_items)
        assert any(item["row_number"] == 9 for item in dup_items)

        # 4. GET /api/v1/runs/{run_id}/logs (structured JSON, level filter, pagination)
        logs_all = seeded_client.get(f"/api/v1/runs/{run_id}/logs", params={"limit": 50, "offset": 0})
        assert logs_all.status_code == 200, logs_all.text
        logs_body = logs_all.json()
        all_log_items = extract_items(logs_body)
        assert len(all_log_items) >= 2
        assert logs_body.get("total", len(all_log_items)) >= len(all_log_items)
        for entry in all_log_items:
            for field in ("level", "stage", "message", "context_json", "logged_at"):
                assert field in entry, f"RunLog item missing '{field}': {entry}"
            assert isinstance(entry["context_json"], dict)

        logs_info = seeded_client.get(f"/api/v1/runs/{run_id}/logs", params={"level": "INFO"})
        assert logs_info.status_code == 200
        info_items = extract_items(logs_info.json())
        assert len(info_items) >= 1
        assert all(str(item["level"]).upper() == "INFO" for item in info_items)

        logs_p1 = seeded_client.get(f"/api/v1/runs/{run_id}/logs", params={"limit": 1, "offset": 0})
        logs_p2 = seeded_client.get(f"/api/v1/runs/{run_id}/logs", params={"limit": 1, "offset": 1})
        assert logs_p1.status_code == 200 and logs_p2.status_code == 200
        assert len(extract_items(logs_p1.json())) == 1
        assert len(extract_items(logs_p2.json())) == 1

    def test_worker_fail_on_error_and_max_error_ratio_dead_job_zero_loaded_preserving_diagnostics(
        self,
        seeded_client: Any,
        seeded_db: Any,
        admin_headers: dict[str, str],
        repo_root: Path,
    ) -> None:
        from app.worker.executor import execute_job
        from app.worker.queue import claim_next_job

        csv_bytes = (repo_root / "examples" / "orders_with_errors.csv").read_bytes()

        # Case A: failure_policy = "fail_on_error"
        _, fail_run_id, fail_job_id = _create_csv_pipeline_and_trigger(
            seeded_client,
            admin_headers,
            csv_filename="orders_with_errors.csv",
            csv_bytes=csv_bytes,
            name="Orders Fail On Error",
            target_dataset="orders_fail_on_error_ds",
            expected_schema_json=ORDERS_FULL_6_SCHEMA,
            quality_rules_json=_orders_quality_rules(failure_policy="fail_on_error"),
        )
        claimed_a = claim_next_job(seeded_db, "worker-slice4-fail", lease_seconds=60)
        assert claimed_a is not None and str(claimed_a.id) == fail_job_id
        execute_job(seeded_db, claimed_a, "worker-slice4-fail", chunksize=5)
        seeded_db.commit()

        fail_run_uuid = uuid.UUID(fail_run_id)
        fail_run = seeded_db.get(PipelineRun, fail_run_uuid)
        fail_job = seeded_db.get(JobQueue, uuid.UUID(fail_job_id))
        assert fail_run is not None and fail_job is not None
        assert fail_run.status == "FAILED"
        assert fail_job.status == "DEAD"
        assert fail_job.attempts == 1  # Permanent quality failure: no retries
        assert fail_run.rows_loaded == 0
        assert fail_run.rows_quarantined >= 8

        proc_count_a = int(
            seeded_db.scalar(
                sa.select(sa.func.count(DatasetProcessedRecord.id)).where(
                    DatasetProcessedRecord.pipeline_run_id == fail_run_uuid
                )
            )
            or 0
        )
        assert proc_count_a == 0, "fail_on_error must persist 0 rows in dataset_processed_records."

        # Quality report and quarantine records MUST be preserved for diagnosis
        assert seeded_client.get(f"/api/v1/runs/{fail_run_id}/quality").status_code == 200
        q_resp_a = seeded_client.get(f"/api/v1/runs/{fail_run_id}/quarantine")
        assert q_resp_a.status_code == 200 and q_resp_a.json()["total"] >= 8
        inc_count_a = int(
            seeded_db.scalar(
                sa.select(sa.func.count(Incident.id)).where(Incident.pipeline_run_id == fail_run_uuid)
            )
            or 0
        )
        assert inc_count_a >= 1

        # Case B: quarantine_partial with max_error_ratio=0.20 (8/10 = 0.80 > 0.20 -> FAILED + DEAD)
        _, ratio_run_id, ratio_job_id = _create_csv_pipeline_and_trigger(
            seeded_client,
            admin_headers,
            csv_filename="orders_with_errors.csv",
            csv_bytes=csv_bytes,
            name="Orders Max Error Ratio",
            target_dataset="orders_max_ratio_ds",
            expected_schema_json=ORDERS_FULL_6_SCHEMA,
            quality_rules_json=_orders_quality_rules(
                failure_policy="quarantine_partial",
                max_error_ratio=0.20,
            ),
        )
        claimed_b = claim_next_job(seeded_db, "worker-slice4-ratio", lease_seconds=60)
        assert claimed_b is not None and str(claimed_b.id) == ratio_job_id
        execute_job(seeded_db, claimed_b, "worker-slice4-ratio", chunksize=5)
        seeded_db.commit()

        ratio_run_uuid = uuid.UUID(ratio_run_id)
        ratio_run = seeded_db.get(PipelineRun, ratio_run_uuid)
        ratio_job = seeded_db.get(JobQueue, uuid.UUID(ratio_job_id))
        assert ratio_run is not None and ratio_job is not None
        assert ratio_run.status == "FAILED"
        assert ratio_job.status == "DEAD"
        assert ratio_job.attempts == 1
        assert ratio_run.rows_loaded == 0

        proc_count_b = int(
            seeded_db.scalar(
                sa.select(sa.func.count(DatasetProcessedRecord.id)).where(
                    DatasetProcessedRecord.pipeline_run_id == ratio_run_uuid
                )
            )
            or 0
        )
        assert proc_count_b == 0
        assert seeded_client.get(f"/api/v1/runs/{ratio_run_id}/quality").status_code == 200
        assert seeded_client.get(f"/api/v1/runs/{ratio_run_id}/quarantine").json()["total"] >= 8

    def test_worker_orders_valid_csv_succeeds_with_zero_quarantine_and_no_incident(
        self,
        seeded_client: Any,
        seeded_db: Any,
        admin_headers: dict[str, str],
        repo_root: Path,
    ) -> None:
        from app.worker.executor import execute_job
        from app.worker.queue import claim_next_job

        csv_bytes = (repo_root / "examples" / "orders_valid.csv").read_bytes()
        _, run_id, job_id = _create_csv_pipeline_and_trigger(
            seeded_client,
            admin_headers,
            csv_filename="orders_valid.csv",
            csv_bytes=csv_bytes,
            name="Orders Valid Clean Pipeline",
            target_dataset="orders_valid_clean_ds",
            expected_schema_json=ORDERS_FULL_6_SCHEMA,
            transform_rules_json={
                "trim": ["order_id", "customer_email", "currency", "status"],
                "cast": {"amount": "float", "order_date": "datetime"},
                "record_key_fields": ["order_id"],
            },
            quality_rules_json=_orders_quality_rules(failure_policy="quarantine_partial"),
        )
        claimed = claim_next_job(seeded_db, "worker-slice4-valid", lease_seconds=60)
        assert claimed is not None and str(claimed.id) == job_id
        execute_job(seeded_db, claimed, "worker-slice4-valid", chunksize=4)
        seeded_db.commit()

        run_uuid = uuid.UUID(run_id)
        run_row = seeded_db.get(PipelineRun, run_uuid)
        assert run_row is not None
        assert run_row.status == "SUCCESS"
        assert run_row.rows_extracted == 10
        assert run_row.rows_loaded == 10
        assert run_row.rows_quarantined == 0

        detail = seeded_client.get(f"/api/v1/runs/{run_id}").json()
        assert detail["schema_drift_detected"] is False
        assert detail["incidents"] == []

        quality = seeded_client.get(f"/api/v1/runs/{run_id}/quality").json()
        assert quality["total_rows"] == 10
        assert quality["valid_rows"] == 10
        assert quality["invalid_rows"] == 0
        assert quality["schema_drift_detected"] is False

        quarantine = seeded_client.get(f"/api/v1/runs/{run_id}/quarantine").json()
        assert quarantine["total"] == 0
        assert quarantine["items"] == []

        inc_count = int(
            seeded_db.scalar(
                sa.select(sa.func.count(Incident.id)).where(Incident.pipeline_run_id == run_uuid)
            )
            or 0
        )
        assert inc_count == 0

    def test_run_detail_logs_quality_and_quarantine_return_404_for_missing_run(
        self, seeded_client: Any
    ) -> None:
        missing_id = str(uuid.uuid4())
        assert seeded_client.get(f"/api/v1/runs/{missing_id}").status_code == 404
        assert seeded_client.get(f"/api/v1/runs/{missing_id}/logs").status_code == 404
        assert seeded_client.get(f"/api/v1/runs/{missing_id}/quality").status_code == 404
        assert seeded_client.get(f"/api/v1/runs/{missing_id}/quarantine").status_code == 404


class TestIncidentsIdempotencyFiltersAndRbac:
    """Verify automatic incident idempotency by (pipeline_run_id, category), filters, GET, and PATCH RBAC."""

    def test_automatic_incidents_are_idempotent_per_run_and_category_on_reexecution(
        self,
        seeded_client: Any,
        seeded_db: Any,
        admin_headers: dict[str, str],
        repo_root: Path,
    ) -> None:
        from app.worker.executor import execute_job
        from app.worker.queue import claim_next_job

        csv_bytes = (repo_root / "examples" / "orders_with_errors.csv").read_bytes()
        _, run_id, job_id = _create_csv_pipeline_and_trigger(
            seeded_client,
            admin_headers,
            csv_filename="orders_with_errors.csv",
            csv_bytes=csv_bytes,
            name="Idempotent Incidents Pipeline",
            target_dataset="idempotent_incidents_ds",
            expected_schema_json=ORDERS_CORE_5_SCHEMA,
            quality_rules_json=_orders_quality_rules(failure_policy="quarantine_partial"),
        )
        claimed = claim_next_job(seeded_db, "worker-inc-1", lease_seconds=60)
        assert claimed is not None and str(claimed.id) == job_id

        execute_job(seeded_db, claimed, "worker-inc-1", chunksize=3)
        seeded_db.commit()

        run_uuid = uuid.UUID(run_id)
        incidents_first = list(
            seeded_db.scalars(sa.select(Incident).where(Incident.pipeline_run_id == run_uuid)).all()
        )
        assert len(incidents_first) >= 1
        categories_first = [getattr(inc, "category", None) for inc in incidents_first]
        assert all(cat is not None and str(cat).strip() for cat in categories_first), (
            "Automatic incidents must populate a non-empty 'category'."
        )
        assert len(categories_first) == len(set(categories_first)), (
            f"Duplicate incident categories created for the same run: {categories_first}"
        )

        # Simulate re-delivery / re-execution of the exact same run_id
        execute_job(seeded_db, claimed, "worker-inc-2", chunksize=3)
        seeded_db.commit()

        incidents_second = list(
            seeded_db.scalars(sa.select(Incident).where(Incident.pipeline_run_id == run_uuid)).all()
        )
        assert len(incidents_second) == len(incidents_first), (
            "Re-executing the same run must NEVER duplicate incidents for (pipeline_run_id, category)."
        )
        assert {inc.id for inc in incidents_second} == {inc.id for inc in incidents_first}

    def test_incidents_list_filters_get_detail_and_patch_admin_lifecycle(
        self,
        seeded_client: Any,
        seeded_db: Any,
        admin_headers: dict[str, str],
        viewer_headers: dict[str, str],
        repo_root: Path,
    ) -> None:
        from app.worker.executor import execute_job
        from app.worker.queue import claim_next_job

        # Generate real automatic incidents via worker run so category & pipeline_id are populated
        csv_bytes = (repo_root / "examples" / "orders_with_errors.csv").read_bytes()
        pipeline_id, _run_id, job_id = _create_csv_pipeline_and_trigger(
            seeded_client,
            admin_headers,
            csv_filename="orders_with_errors.csv",
            csv_bytes=csv_bytes,
            name="Incidents Lifecycle Pipeline",
            target_dataset="incidents_lifecycle_ds",
            expected_schema_json=ORDERS_CORE_5_SCHEMA,
            quality_rules_json=_orders_quality_rules(failure_policy="quarantine_partial"),
        )
        claimed = claim_next_job(seeded_db, "worker-inc-life", lease_seconds=60)
        assert claimed is not None and str(claimed.id) == job_id
        execute_job(seeded_db, claimed, "worker-inc-life", chunksize=5)
        seeded_db.commit()

        # 1. GET /api/v1/incidents (Demo + Admin) with status, severity, pipeline_id, category, pagination
        seeded_client.cookies.clear()
        list_resp = seeded_client.get(
            "/api/v1/incidents",
            params={"pipeline_id": pipeline_id, "status": "open", "limit": 10, "offset": 0},
        )
        assert list_resp.status_code == 200, list_resp.text
        list_body = list_resp.json()
        items = extract_items(list_body)
        assert len(items) >= 1
        assert list_body.get("total", len(items)) >= len(items)

        target_inc = items[0]
        inc_id = str(target_inc["id"])
        inc_severity = str(target_inc["severity"])
        inc_category = str(target_inc["category"])
        assert target_inc["pipeline_id"] == pipeline_id
        assert target_inc["status"] == "open"
        assert inc_category

        # Filter by severity and category
        filtered_resp = seeded_client.get(
            "/api/v1/incidents",
            params={
                "pipeline_id": pipeline_id,
                "severity": inc_severity,
                "category": inc_category,
            },
            headers=admin_headers,
        )
        assert filtered_resp.status_code == 200
        filtered_items = extract_items(filtered_resp.json())
        assert len(filtered_items) >= 1
        assert all(
            str(i["pipeline_id"]) == pipeline_id
            and str(i["severity"]) == inc_severity
            and str(i["category"]) == inc_category
            for i in filtered_items
        )

        # 2. GET /api/v1/incidents/{id} (Demo + Admin + 404)
        seeded_client.cookies.clear()
        get_demo = seeded_client.get(f"/api/v1/incidents/{inc_id}")
        assert get_demo.status_code == 200, get_demo.text
        assert get_demo.json()["id"] == inc_id

        get_admin = seeded_client.get(f"/api/v1/incidents/{inc_id}", headers=admin_headers)
        assert get_admin.status_code == 200
        assert get_admin.json()["id"] == inc_id

        assert seeded_client.get(f"/api/v1/incidents/{uuid.uuid4()}").status_code == 404

        # 3. PATCH /api/v1/incidents/{id} RBAC (401 unauth, 403 viewer, 404 missing, 422 invalid status)
        seeded_client.cookies.clear()
        assert (
            seeded_client.patch(f"/api/v1/incidents/{inc_id}", json={"status": "acknowledged"}).status_code
            == 401
        )
        assert (
            seeded_client.patch(
                f"/api/v1/incidents/{inc_id}",
                json={"status": "acknowledged"},
                headers=viewer_headers,
            ).status_code
            == 403
        )
        assert (
            seeded_client.patch(
                f"/api/v1/incidents/{uuid.uuid4()}",
                json={"status": "acknowledged"},
                headers=admin_headers,
            ).status_code
            == 404
        )
        assert (
            seeded_client.patch(
                f"/api/v1/incidents/{inc_id}",
                json={"status": "not_a_valid_status"},
                headers=admin_headers,
            ).status_code
            == 422
        )

        # 4. Lifecycle: open -> acknowledged -> resolved (sets resolved_at/by) -> open (clears both)
        ack_resp = seeded_client.patch(
            f"/api/v1/incidents/{inc_id}",
            json={"status": "acknowledged"},
            headers=admin_headers,
        )
        assert ack_resp.status_code == 200, ack_resp.text
        ack_data = ack_resp.json()
        assert ack_data["status"] == "acknowledged"
        assert ack_data["resolved_at"] is None
        assert ack_data.get("resolved_by") is None

        resolve_resp = seeded_client.patch(
            f"/api/v1/incidents/{inc_id}",
            json={"status": "resolved", "root_cause": "CSV source schema updated upstream."},
            headers=admin_headers,
        )
        assert resolve_resp.status_code == 200, resolve_resp.text
        res_data = resolve_resp.json()
        assert res_data["status"] == "resolved"
        assert res_data["resolved_at"] is not None
        assert res_data.get("resolved_by") is not None

        reopen_resp = seeded_client.patch(
            f"/api/v1/incidents/{inc_id}",
            json={"status": "open"},
            headers=admin_headers,
        )
        assert reopen_resp.status_code == 200, reopen_resp.text
        reopen_data = reopen_resp.json()
        assert reopen_data["status"] == "open"
        assert reopen_data["resolved_at"] is None
        assert reopen_data.get("resolved_by") is None
