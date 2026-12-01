"""Integration tests for Slice 3 Pipelines CRUD, Trigger RBAC/Idempotency/429, Worker E2E, and SKIP LOCKED."""

from __future__ import annotations

import base64
import threading
import uuid
from collections.abc import Generator
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa

from app.db.models import JobQueue, Pipeline, PipelineRun, RateLimitWindow, User
from tests.conftest import _clear_settings_cache, extract_items

TEST_ENCRYPTION_KEY = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode("ascii")

CUSTOM_CSV_BYTES = (
    b"OrderID,CustomerEmail,Amount,Status,OrderDate\n"
    b" ORD-501 ,ana@example.com,199.90,paid,2026-11-10\n"
    b" ORD-502 ,bruno@example.com,49.50,cancelled,2026-11-11\n"
    b" ORD-503 ,carla@example.com,350.00,paid,2026-11-12\n"
    b" ORD-504 ,diego@example.com,120.25,paid,2026-11-13\n"
)


@pytest.fixture(autouse=True)
def _configure_slice3_env(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """Ensure valid AES-256-GCM credentials key is active for Slice 3 integration tests."""
    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEY", TEST_ENCRYPTION_KEY)
    monkeypatch.setenv("CREDENTIALS_KEY_VERSION", "1")
    _clear_settings_cache()
    yield
    _clear_settings_cache()


@pytest.fixture()
def viewer_headers(seeded_db: Any) -> dict[str, str]:
    """Create an authenticated non-admin user and return Bearer headers for 403 RBAC checks."""
    from app.core.security import create_access_token, hash_password

    viewer_email = "viewer-slice3@dataopshub.local"
    viewer = seeded_db.scalar(sa.select(User).where(User.email == viewer_email))
    if viewer is None:
        viewer = User(
            email=viewer_email,
            password_hash=hash_password("ViewerPass#2026!"),
            full_name="Read-Only Viewer",
            role="viewer",
            is_active=True,
        )
        seeded_db.add(viewer)
        seeded_db.commit()

    token = create_access_token({"sub": viewer_email, "role": "viewer"})
    return {"Authorization": f"Bearer {token}"}


def _assert_pipeline_detail_shape(payload: dict[str, Any]) -> None:
    """Assert every required Slice 3 pipeline detail field is present."""
    required_fields = (
        "id",
        "name",
        "description",
        "source_id",
        "target_dataset",
        "expected_schema_json",
        "transform_rules_json",
        "quality_rules_json",
        "schedule_type",
        "schedule_expr",
        "next_run_at",
        "is_active",
        "is_demo_seed",
    )
    for field in required_fields:
        assert field in payload, f"Pipeline response missing required field '{field}': {sorted(payload)}"


def _get_demo_source_id(seeded_client: Any) -> str:
    resp = seeded_client.get("/api/v1/sources")
    assert resp.status_code == 200
    sources = extract_items(resp.json())
    csv_sources = [s for s in sources if s.get("source_type") == "csv"]
    assert csv_sources, "Seeded DB must contain at least one CSV data source."
    return str(csv_sources[0]["id"])


def _get_demo_pipeline(seeded_client: Any) -> dict[str, Any]:
    resp = seeded_client.get("/api/v1/pipelines")
    assert resp.status_code == 200
    pipelines = extract_items(resp.json())
    demo_pipelines = [p for p in pipelines if p.get("is_demo_seed") is True and p.get("is_active") is True]
    assert demo_pipelines, f"Expected at least one active demo pipeline in seed; got: {pipelines}"
    return demo_pipelines[0]


def _create_custom_pipeline(
    seeded_client: Any,
    admin_headers: dict[str, str],
    *,
    source_id: str,
    name: str = "Custom Orders Pipeline",
    target_dataset: str = "custom_orders_clean",
    schedule_type: str = "manual",
    schedule_expr: str | None = None,
    is_active: bool = True,
    expected_schema_json: dict[str, Any] | None = None,
    transform_rules_json: dict[str, Any] | None = None,
    quality_rules_json: dict[str, Any] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name,
        "description": "Integration test custom pipeline",
        "source_id": source_id,
        "target_dataset": target_dataset,
        "expected_schema_json": expected_schema_json or {},
        "transform_rules_json": transform_rules_json or {},
        "quality_rules_json": quality_rules_json or {},
        "schedule_type": schedule_type,
        "schedule_expr": schedule_expr,
        "is_active": is_active,
    }
    resp = seeded_client.post("/api/v1/pipelines", json=body, headers=admin_headers)
    assert resp.status_code == 201, f"Expected 201 creating pipeline, got {resp.status_code}: {resp.text}"
    return resp.json()


class TestPipelinesCrudAndValidation:
    """Verify GET/POST/PATCH/DELETE /api/v1/pipelines contracts, RBAC, and validation rules."""

    def test_list_and_get_pipeline_return_full_details_in_demo_and_admin_modes(
        self, seeded_client: Any, admin_headers: dict[str, str]
    ) -> None:
        seeded_client.cookies.clear()
        list_demo = seeded_client.get("/api/v1/pipelines")
        assert list_demo.status_code == 200
        items = extract_items(list_demo.json())
        assert len(items) >= 1
        _assert_pipeline_detail_shape(items[0])
        assert any(p["is_demo_seed"] is True for p in items)

        pipeline_id = items[0]["id"]
        detail_demo = seeded_client.get(f"/api/v1/pipelines/{pipeline_id}")
        assert detail_demo.status_code == 200
        _assert_pipeline_detail_shape(detail_demo.json())
        assert detail_demo.json()["id"] == pipeline_id

        detail_admin = seeded_client.get(f"/api/v1/pipelines/{pipeline_id}", headers=admin_headers)
        assert detail_admin.status_code == 200
        assert detail_admin.json()["id"] == pipeline_id

        missing = seeded_client.get(f"/api/v1/pipelines/{uuid.uuid4()}")
        assert missing.status_code == 404

    def test_create_pipeline_requires_admin_and_supports_manual_interval_cron(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        viewer_headers: dict[str, str],
    ) -> None:
        source_id = _get_demo_source_id(seeded_client)
        payload = {
            "name": "Auth Check Pipeline",
            "description": "RBAC check",
            "source_id": source_id,
            "target_dataset": "rbac_check_ds",
            "schedule_type": "manual",
            "schedule_expr": None,
        }

        seeded_client.cookies.clear()
        assert seeded_client.post("/api/v1/pipelines", json=payload).status_code == 401
        assert (
            seeded_client.post("/api/v1/pipelines", json=payload, headers=viewer_headers).status_code == 403
        )

        manual_pipe = _create_custom_pipeline(
            seeded_client,
            admin_headers,
            source_id=source_id,
            name="Manual Pipeline",
            target_dataset="manual_orders_ds",
            schedule_type="manual",
            schedule_expr=None,
        )
        _assert_pipeline_detail_shape(manual_pipe)
        assert manual_pipe["schedule_type"] == "manual"
        assert manual_pipe["next_run_at"] is None
        assert manual_pipe["is_demo_seed"] is False

        interval_pipe = _create_custom_pipeline(
            seeded_client,
            admin_headers,
            source_id=source_id,
            name="Interval Pipeline",
            target_dataset="interval_orders_ds",
            schedule_type="interval",
            schedule_expr="15m",
        )
        assert interval_pipe["schedule_type"] == "interval"
        assert interval_pipe["schedule_expr"] == "15m"
        assert interval_pipe["next_run_at"] is not None

        cron_pipe = _create_custom_pipeline(
            seeded_client,
            admin_headers,
            source_id=source_id,
            name="Cron Pipeline",
            target_dataset="cron_orders_ds",
            schedule_type="cron",
            schedule_expr="0 6 * * *",
        )
        assert cron_pipe["schedule_type"] == "cron"
        assert cron_pipe["schedule_expr"] == "0 6 * * *"
        assert cron_pipe["next_run_at"] is not None

    def test_create_pipeline_rejects_missing_source_unsafe_target_dataset_and_invalid_schedule(
        self, seeded_client: Any, admin_headers: dict[str, str]
    ) -> None:
        source_id = _get_demo_source_id(seeded_client)

        # Nonexistent source_id -> 404 or 422
        missing_source_resp = seeded_client.post(
            "/api/v1/pipelines",
            json={
                "name": "Missing Source",
                "source_id": str(uuid.uuid4()),
                "target_dataset": "valid_dataset_name",
                "schedule_type": "manual",
            },
            headers=admin_headers,
        )
        assert missing_source_resp.status_code in (404, 422)

        # Invalid target_dataset (must match ^[a-z][a-z0-9_]{1,62}$)
        invalid_datasets = [
            "a",
            "Uppercase_Name",
            "1starts_with_digit",
            "has-hyphen",
            "orders; DROP TABLE users;--",
            "a" * 64,
        ]
        for bad_ds in invalid_datasets:
            resp = seeded_client.post(
                "/api/v1/pipelines",
                json={
                    "name": "Bad Dataset",
                    "source_id": source_id,
                    "target_dataset": bad_ds,
                    "schedule_type": "manual",
                },
                headers=admin_headers,
            )
            assert resp.status_code == 422, (
                f"Expected 422 for target_dataset={bad_ds!r}, got {resp.status_code}"
            )

        # Invalid schedule_type / schedule_expr
        bad_schedules = [
            ("daily", "1d"),
            ("cron", "99 99 * * *"),
            ("cron", None),
            ("interval", "0s"),
            ("interval", "-5m"),
            ("interval", "not-an-interval"),
            ("interval", None),
        ]
        for sched_type, sched_expr in bad_schedules:
            resp = seeded_client.post(
                "/api/v1/pipelines",
                json={
                    "name": "Bad Schedule",
                    "source_id": source_id,
                    "target_dataset": "valid_sched_ds",
                    "schedule_type": sched_type,
                    "schedule_expr": sched_expr,
                },
                headers=admin_headers,
            )
            assert resp.status_code == 422, (
                f"Expected 422 for schedule=({sched_type!r}, {sched_expr!r}), got {resp.status_code}"
            )

    def test_patch_pipeline_requires_admin_and_recalculates_next_run_at(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        viewer_headers: dict[str, str],
    ) -> None:
        source_id = _get_demo_source_id(seeded_client)
        created = _create_custom_pipeline(
            seeded_client,
            admin_headers,
            source_id=source_id,
            name="Patchable Pipeline",
            target_dataset="patchable_ds",
            schedule_type="manual",
            schedule_expr=None,
        )
        pipe_id = created["id"]

        seeded_client.cookies.clear()
        assert seeded_client.patch(f"/api/v1/pipelines/{pipe_id}", json={"name": "Nope"}).status_code == 401
        assert (
            seeded_client.patch(
                f"/api/v1/pipelines/{pipe_id}", json={"name": "Nope"}, headers=viewer_headers
            ).status_code
            == 403
        )
        assert (
            seeded_client.patch(
                f"/api/v1/pipelines/{uuid.uuid4()}", json={"name": "Missing"}, headers=admin_headers
            ).status_code
            == 404
        )

        # Switch manual -> cron: next_run_at must be populated
        patch_to_cron = seeded_client.patch(
            f"/api/v1/pipelines/{pipe_id}",
            json={
                "name": "Patchable Pipeline v2",
                "schedule_type": "cron",
                "schedule_expr": "*/15 * * * *",
                "transform_rules_json": {"trim": True},
            },
            headers=admin_headers,
        )
        assert patch_to_cron.status_code == 200
        body = patch_to_cron.json()
        assert body["name"] == "Patchable Pipeline v2"
        assert body["schedule_type"] == "cron"
        assert body["schedule_expr"] == "*/15 * * * *"
        assert body["next_run_at"] is not None
        assert body["transform_rules_json"] == {"trim": True}

        # Switch cron -> manual: next_run_at must clear to None
        patch_to_manual = seeded_client.patch(
            f"/api/v1/pipelines/{pipe_id}",
            json={"schedule_type": "manual", "schedule_expr": None, "is_active": False},
            headers=admin_headers,
        )
        assert patch_to_manual.status_code == 200
        assert patch_to_manual.json()["next_run_at"] is None
        assert patch_to_manual.json()["is_active"] is False

    def test_delete_pipeline_blocks_demo_seed_and_deletes_custom_pipeline(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        viewer_headers: dict[str, str],
    ) -> None:
        demo_pipe = _get_demo_pipeline(seeded_client)
        source_id = _get_demo_source_id(seeded_client)
        custom_pipe = _create_custom_pipeline(
            seeded_client,
            admin_headers,
            source_id=source_id,
            name="Deletable Custom Pipeline",
            target_dataset="deletable_custom_ds",
        )

        seeded_client.cookies.clear()
        assert seeded_client.delete(f"/api/v1/pipelines/{custom_pipe['id']}").status_code == 401
        assert (
            seeded_client.delete(f"/api/v1/pipelines/{custom_pipe['id']}", headers=viewer_headers).status_code
            == 403
        )
        assert (
            seeded_client.delete(f"/api/v1/pipelines/{uuid.uuid4()}", headers=admin_headers).status_code
            == 404
        )

        # Demo-seeded pipeline cannot be deleted (403)
        del_demo = seeded_client.delete(f"/api/v1/pipelines/{demo_pipe['id']}", headers=admin_headers)
        assert del_demo.status_code == 403
        assert seeded_client.get(f"/api/v1/pipelines/{demo_pipe['id']}").status_code == 200

        # Custom pipeline is deleted cleanly (204)
        del_custom = seeded_client.delete(f"/api/v1/pipelines/{custom_pipe['id']}", headers=admin_headers)
        assert del_custom.status_code == 204
        assert seeded_client.get(f"/api/v1/pipelines/{custom_pipe['id']}").status_code == 404


class TestPipelineTriggerRbacIdempotencyAndRateLimit:
    """Verify POST /api/v1/pipelines/{id}/trigger across Demo/Admin modes, Idempotency-Key, and 429."""

    def test_demo_trigger_allowed_on_demo_seed_blocked_on_custom_and_rate_limited(
        self, seeded_client: Any, seeded_db: Any, admin_headers: dict[str, str]
    ) -> None:
        demo_pipe = _get_demo_pipeline(seeded_client)
        source_id = _get_demo_source_id(seeded_client)
        custom_pipe = _create_custom_pipeline(
            seeded_client,
            admin_headers,
            source_id=source_id,
            name="Admin-Only Trigger Pipeline",
            target_dataset="admin_only_trigger_ds",
        )

        seeded_client.cookies.clear()

        # Demo mode cannot trigger a custom (is_demo_seed=False) pipeline
        blocked = seeded_client.post(f"/api/v1/pipelines/{custom_pipe['id']}/trigger")
        assert blocked.status_code in (401, 403)

        # Demo mode CAN trigger an active demo-seeded pipeline -> 202 Accepted
        first_demo = seeded_client.post(
            f"/api/v1/pipelines/{demo_pipe['id']}/trigger",
            headers={"Idempotency-Key": f"demo-trigger-{uuid.uuid4().hex}"},
        )
        assert first_demo.status_code == 202, first_demo.text
        data = first_demo.json()
        assert data["pipeline_id"] == demo_pipe["id"]
        assert data["status"] == "PENDING"
        assert data.get("run_id") and data.get("job_id")

        run_row = seeded_db.get(PipelineRun, uuid.UUID(data["run_id"]))
        job_row = seeded_db.get(JobQueue, uuid.UUID(data["job_id"]))
        assert run_row is not None and run_row.status == "PENDING" and run_row.trigger_type == "demo"
        assert job_row is not None and job_row.status == "QUEUED" and job_row.pipeline_run_id == run_row.id

        # Repeated Demo triggers without reusing Idempotency-Key hit persistent 429 rate limit
        saw_429 = False
        for idx in range(30):
            resp = seeded_client.post(
                f"/api/v1/pipelines/{demo_pipe['id']}/trigger",
                headers={"Idempotency-Key": f"demo-rl-{idx}-{uuid.uuid4().hex}"},
            )
            if resp.status_code == 429:
                saw_429 = True
                break
            assert resp.status_code == 202, (
                f"Unexpected status during Demo rate-limit probe: {resp.status_code}"
            )

        assert saw_429, "Demo trigger must enforce persistent rate limit (429 Too Many Requests)."
        rate_limit_rows = list(seeded_db.scalars(sa.select(RateLimitWindow)).all())
        assert len(rate_limit_rows) >= 1
        assert any(row.request_count >= 1 for row in rate_limit_rows)

    def test_admin_trigger_idempotency_key_and_inactive_or_missing_pipeline(
        self, seeded_client: Any, seeded_db: Any, admin_headers: dict[str, str]
    ) -> None:
        source_id = _get_demo_source_id(seeded_client)
        custom_pipe = _create_custom_pipeline(
            seeded_client,
            admin_headers,
            source_id=source_id,
            name="Admin Active Pipeline",
            target_dataset="admin_active_ds",
            is_active=True,
        )
        inactive_pipe = _create_custom_pipeline(
            seeded_client,
            admin_headers,
            source_id=source_id,
            name="Admin Inactive Pipeline",
            target_dataset="admin_inactive_ds",
            is_active=False,
        )

        # Inactive -> 409 or 422; Nonexistent -> 404
        assert seeded_client.post(
            f"/api/v1/pipelines/{inactive_pipe['id']}/trigger", headers=admin_headers
        ).status_code in (409, 422)
        assert (
            seeded_client.post(f"/api/v1/pipelines/{uuid.uuid4()}/trigger", headers=admin_headers).status_code
            == 404
        )

        # Idempotency-Key prevents duplicate pipeline_runs and job_queue entries
        idem_key = f"idem-admin-{uuid.uuid4().hex}"
        headers_with_idem = {**admin_headers, "Idempotency-Key": idem_key}

        resp_1 = seeded_client.post(
            f"/api/v1/pipelines/{custom_pipe['id']}/trigger", headers=headers_with_idem
        )
        assert resp_1.status_code == 202
        body_1 = resp_1.json()
        assert body_1["status"] == "PENDING"

        run_row = seeded_db.get(PipelineRun, uuid.UUID(body_1["run_id"]))
        assert run_row is not None and run_row.trigger_type == "manual"

        runs_before = seeded_db.scalar(
            sa.select(sa.func.count(PipelineRun.id)).where(
                PipelineRun.pipeline_id == uuid.UUID(custom_pipe["id"])
            )
        )
        jobs_before = seeded_db.scalar(sa.select(sa.func.count(JobQueue.id)))

        resp_2 = seeded_client.post(
            f"/api/v1/pipelines/{custom_pipe['id']}/trigger", headers=headers_with_idem
        )
        assert resp_2.status_code in (200, 202)
        body_2 = resp_2.json()
        assert body_2["run_id"] == body_1["run_id"]
        assert body_2["job_id"] == body_1["job_id"]

        runs_after = seeded_db.scalar(
            sa.select(sa.func.count(PipelineRun.id)).where(
                PipelineRun.pipeline_id == uuid.UUID(custom_pipe["id"])
            )
        )
        jobs_after = seeded_db.scalar(sa.select(sa.func.count(JobQueue.id)))
        assert runs_after == runs_before
        assert jobs_after == jobs_before


class TestEndToEndTriggerWorkerAndProcessedSample:
    """Verify full API -> Queue -> Worker -> GET /api/v1/runs/{run_id}/processed-sample flow."""

    def test_trigger_execute_and_fetch_paginated_processed_sample(
        self, seeded_client: Any, seeded_db: Any, admin_headers: dict[str, str]
    ) -> None:
        from app.worker.executor import execute_job
        from app.worker.queue import claim_next_job

        # 1. Create a CSV source and upload CSV bytes
        src_resp = seeded_client.post(
            "/api/v1/sources",
            json={
                "name": "Slice 3 E2E CSV Source",
                "source_type": "csv",
                "config": {"delimiter": ",", "encoding": "utf-8"},
            },
            headers=admin_headers,
        )
        assert src_resp.status_code == 201, src_resp.text
        source_id = src_resp.json()["id"]

        upload_resp = seeded_client.post(
            f"/api/v1/sources/{source_id}/upload-csv",
            files={"file": ("e2e_orders.csv", CUSTOM_CSV_BYTES, "text/csv")},
            headers=admin_headers,
        )
        assert upload_resp.status_code == 201, upload_resp.text

        # 2. Create custom pipeline with rename, trim, cast, filter, and Pandera schema
        pipeline = _create_custom_pipeline(
            seeded_client,
            admin_headers,
            source_id=source_id,
            name="E2E Orders Transform Pipeline",
            target_dataset="e2e_orders_processed",
            expected_schema_json={
                "columns": {
                    "order_id": {"type": "str", "nullable": False},
                    "amount": {"type": "float", "nullable": False},
                }
            },
            transform_rules_json={
                "rename": {
                    "OrderID": "order_id",
                    "CustomerEmail": "customer_email",
                    "Amount": "amount",
                    "Status": "status",
                    "OrderDate": "order_date",
                },
                "trim": ["order_id", "status"],
                "cast": {"amount": "float", "order_date": "date"},
                "filters": [{"column": "status", "op": "eq", "value": "paid"}],
                "record_key_fields": ["order_id"],
            },
        )

        # 3. Trigger via API -> 202 Accepted
        trig = seeded_client.post(
            f"/api/v1/pipelines/{pipeline['id']}/trigger",
            headers=admin_headers,
        )
        assert trig.status_code == 202
        run_id = trig.json()["run_id"]
        job_id = trig.json()["job_id"]

        # 4. Worker claims and executes the queued job
        claimed = claim_next_job(seeded_db, "worker-integration-1", lease_seconds=60)
        assert claimed is not None and str(claimed.id) == job_id
        execute_job(seeded_db, claimed, "worker-integration-1")
        seeded_db.commit()

        # 5. Fetch paginated processed sample in Demo mode AND Admin mode
        seeded_client.cookies.clear()
        page_1 = seeded_client.get(
            f"/api/v1/runs/{run_id}/processed-sample",
            params={"limit": 2, "offset": 0},
        )
        assert page_1.status_code == 200, page_1.text
        p1 = page_1.json()
        assert p1["total"] == 3  # 4 raw rows minus 1 cancelled row
        assert p1["limit"] == 2
        assert p1["offset"] == 0
        assert len(p1["items"]) == 2

        first_item = p1["items"][0]
        for key in ("row_number", "record_key", "processed_payload", "processed_at"):
            assert key in first_item, f"processed-sample item missing '{key}': {first_item}"

        assert first_item["row_number"] == 1
        assert first_item["processed_payload"]["order_id"] == "ORD-501"
        assert first_item["processed_payload"]["amount"] == pytest.approx(199.9)
        assert first_item["processed_payload"]["order_date"] == "2026-11-10"

        page_2 = seeded_client.get(
            f"/api/v1/runs/{run_id}/processed-sample",
            params={"limit": 2, "offset": 2},
            headers=admin_headers,
        )
        assert page_2.status_code == 200
        p2 = page_2.json()
        assert p2["total"] == 3
        assert len(p2["items"]) == 1
        # Original 1-based row_number 4 preserved (row 2 was filtered out)
        assert p2["items"][0]["row_number"] == 4
        assert p2["items"][0]["processed_payload"]["order_id"] == "ORD-504"

        # 404 for nonexistent run_id
        missing_sample = seeded_client.get(f"/api/v1/runs/{uuid.uuid4()}/processed-sample")
        assert missing_sample.status_code == 404


class TestPostgresSkipLockedConcurrency:
    """Real PostgreSQL 16 concurrency test verifying FOR UPDATE SKIP LOCKED never double-claims."""

    def test_concurrent_transactions_never_claim_same_job_id_on_postgresql(
        self, db_engine: Any, db_session_factory: Any, seeded_db: Any
    ) -> None:
        if db_engine.dialect.name != "postgresql":
            pytest.skip(
                "Real FOR UPDATE SKIP LOCKED concurrency test requires PostgreSQL (TEST_DATABASE_URL)."
            )

        from app.worker.queue import claim_next_job

        pipeline = seeded_db.scalar(sa.select(Pipeline).limit(1))
        assert pipeline is not None

        now = datetime.now(UTC)

        # Scenario A: 2 QUEUED jobs claimed concurrently while transaction 1 holds its row lock
        job_ids_created: list[uuid.UUID] = []
        for _ in range(2):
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
                available_at=now,
            )
            seeded_db.add(job)
            job_ids_created.append(job.id)
        seeded_db.commit()

        worker_a_claimed = threading.Event()
        release_worker_a = threading.Event()
        results: dict[str, uuid.UUID | None] = {}
        errors: list[BaseException] = []

        def _worker_a() -> None:
            session = db_session_factory()
            try:
                claimed = claim_next_job(session, "pg-worker-a", lease_seconds=60)
                results["a"] = claimed.id if claimed is not None else None
                worker_a_claimed.set()
                # Hold transaction & row lock open while worker B runs SKIP LOCKED
                release_worker_a.wait(timeout=5.0)
                session.commit()
            except BaseException as exc:  # pragma: no cover
                session.rollback()
                errors.append(exc)
            finally:
                session.close()

        def _worker_b() -> None:
            assert worker_a_claimed.wait(timeout=5.0), "Worker A did not claim in time."
            session = db_session_factory()
            try:
                claimed = claim_next_job(session, "pg-worker-b", lease_seconds=60)
                results["b"] = claimed.id if claimed is not None else None
                session.commit()
            except BaseException as exc:  # pragma: no cover
                session.rollback()
                errors.append(exc)
            finally:
                release_worker_a.set()
                session.close()

        thread_a = threading.Thread(target=_worker_a)
        thread_b = threading.Thread(target=_worker_b)
        thread_a.start()
        thread_b.start()
        thread_a.join(timeout=10.0)
        thread_b.join(timeout=10.0)

        assert not errors, f"Concurrent SKIP LOCKED workers raised errors: {errors}"
        assert results.get("a") is not None
        assert results.get("b") is not None
        assert results["a"] != results["b"], "Two concurrent workers must NEVER claim the same job_id!"
        assert {results["a"], results["b"]} == set(job_ids_created)

        # Scenario B: Single remaining job -> second concurrent worker immediately skips and gets None
        single_run = PipelineRun(
            id=uuid.uuid4(),
            pipeline_id=pipeline.id,
            status="PENDING",
            trigger_type="manual",
        )
        seeded_db.add(single_run)
        seeded_db.flush()
        single_job = JobQueue(
            id=uuid.uuid4(),
            pipeline_run_id=single_run.id,
            job_type="pipeline_run",
            status="QUEUED",
            priority=5,
            payload_json={},
            attempts=0,
            max_attempts=3,
            available_at=now,
        )
        seeded_db.add(single_job)
        seeded_db.commit()

        single_claimed = threading.Event()
        single_release = threading.Event()
        single_results: dict[str, uuid.UUID | None] = {}

        def _single_a() -> None:
            session = db_session_factory()
            try:
                claimed = claim_next_job(session, "pg-single-a", lease_seconds=60)
                single_results["a"] = claimed.id if claimed is not None else None
                single_claimed.set()
                single_release.wait(timeout=5.0)
                session.commit()
            finally:
                session.close()

        def _single_b() -> None:
            assert single_claimed.wait(timeout=5.0)
            session = db_session_factory()
            try:
                claimed = claim_next_job(session, "pg-single-b", lease_seconds=60)
                single_results["b"] = claimed.id if claimed is not None else None
                session.commit()
            finally:
                single_release.set()
                session.close()

        ta = threading.Thread(target=_single_a)
        tb = threading.Thread(target=_single_b)
        ta.start()
        tb.start()
        ta.join(timeout=10.0)
        tb.join(timeout=10.0)

        assert single_results.get("a") == single_job.id
        assert single_results.get("b") is None
