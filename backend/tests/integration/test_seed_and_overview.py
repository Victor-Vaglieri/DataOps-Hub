"""Integration tests for Slice 1 idempotent seeding, overview SQL KPIs, and demo read APIs."""

from __future__ import annotations

from typing import Any

from tests.conftest import TEST_ADMIN_EMAIL, TEST_ADMIN_PASSWORD, extract_items


def _snapshot_table_counts(db_engine: Any) -> dict[str, int]:
    """Return row counts for every table present in the test database."""
    from sqlalchemy import inspect, text

    inspector = inspect(db_engine)
    table_names = sorted(inspector.get_table_names())
    counts: dict[str, int] = {}
    with db_engine.connect() as conn:
        for table_name in table_names:
            quoted = f'"{table_name}"'
            count = conn.execute(text(f"SELECT COUNT(*) FROM {quoted}")).scalar_one()
            counts[table_name] = int(count)
    return counts


class TestSeedDemoDataIdempotency:
    """Verify seed_demo_data(session) populates all Slice 1 demo entities without duplication."""

    def test_seed_demo_data_populates_required_tables_and_entities(
        self, db_engine: Any, db_session: Any, app: Any
    ) -> None:
        from fastapi.testclient import TestClient

        from app.services.seed_service import seed_demo_data

        seed_demo_data(db_session)
        db_session.commit()

        counts = _snapshot_table_counts(db_engine)
        assert counts, "Database schema has no tables created."

        for required_table in (
            "quality_reports",
            "quarantine_records",
            "run_logs",
            "incidents",
        ):
            assert required_table in counts, (
                f"Expected table '{required_table}' to exist in schema; found: {sorted(counts)}"
            )
            assert counts[required_table] >= 1, (
                f"Expected seeded table '{required_table}' to have >= 1 row, got {counts[required_table]}."
            )

        with TestClient(app) as client:
            login_resp = client.post(
                "/api/v1/auth/login",
                json={"email": TEST_ADMIN_EMAIL, "password": TEST_ADMIN_PASSWORD},
            )
            assert login_resp.status_code == 200, "Seeded Admin user must be able to log in."

            pipelines = extract_items(client.get("/api/v1/pipelines").json())
            runs = extract_items(client.get("/api/v1/runs").json())
            incidents = extract_items(client.get("/api/v1/incidents").json())

        assert len(pipelines) >= 1, "Seed must create at least one demo pipeline."
        assert len(runs) >= 10, f"Seed must create ~15 historical runs (expected >= 10), got {len(runs)}."

        run_statuses = {str(run.get("status", "")).upper() for run in runs}
        for required_status in ("SUCCESS", "PARTIAL_SUCCESS", "FAILED"):
            assert required_status in run_statuses, (
                f"Seeded runs must include status '{required_status}'; found {run_statuses}."
            )

        incident_statuses = {str(inc.get("status", "")).lower() for inc in incidents}
        assert "open" in incident_statuses, (
            f"Seeded incidents must include at least one open incident; found {incident_statuses}."
        )
        assert incident_statuses & {"resolved", "closed"}, (
            f"Seeded incidents must include at least one resolved incident; found {incident_statuses}."
        )

    def test_seed_demo_data_is_strictly_idempotent_across_repeated_runs(
        self, db_engine: Any, db_session: Any
    ) -> None:
        from app.services.seed_service import seed_demo_data

        seed_demo_data(db_session)
        db_session.commit()
        counts_after_first = _snapshot_table_counts(db_engine)
        assert any(v > 0 for v in counts_after_first.values()), (
            "First seed_demo_data call must insert demo records."
        )

        seed_demo_data(db_session)
        db_session.commit()
        counts_after_second = _snapshot_table_counts(db_engine)

        assert counts_after_second == counts_after_first, (
            "Running seed_demo_data(session) twice must not duplicate any records.\n"
            f"After 1st run: {counts_after_first}\n"
            f"After 2nd run: {counts_after_second}"
        )

    def test_admin_seed_endpoint_is_idempotent(
        self, seeded_client: Any, admin_headers: dict[str, str]
    ) -> None:
        first_seed = seeded_client.post("/api/v1/admin/seed", headers=admin_headers)
        assert first_seed.status_code == 200
        overview_before = seeded_client.get("/api/v1/analytics/overview").json()

        second_seed = seeded_client.post("/api/v1/admin/seed", headers=admin_headers)
        assert second_seed.status_code == 200
        overview_after = seeded_client.get("/api/v1/analytics/overview").json()

        assert overview_after == overview_before, (
            "Calling POST /api/v1/admin/seed repeatedly must keep overview KPIs identical."
        )


class TestAnalyticsOverviewApi:
    """Verify GET /api/v1/analytics/overview SQL KPIs and optional from/to date filters."""

    def test_analytics_overview_returns_expected_kpis_and_consistent_values(self, seeded_client: Any) -> None:
        seeded_client.cookies.clear()
        response = seeded_client.get("/api/v1/analytics/overview")
        assert response.status_code == 200

        data = response.json()
        required_fields = (
            "total_runs",
            "success_count",
            "partial_success_count",
            "failed_count",
            "success_rate",
            "avg_duration_ms",
            "total_rows_processed",
            "total_rows_quarantined",
            "open_incidents",
        )
        for field in required_fields:
            assert field in data, f"GET /api/v1/analytics/overview missing field '{field}'."

        assert isinstance(data["total_runs"], int) and data["total_runs"] >= 10
        assert isinstance(data["success_count"], int) and data["success_count"] >= 1
        assert isinstance(data["partial_success_count"], int) and data["partial_success_count"] >= 1
        assert isinstance(data["failed_count"], int) and data["failed_count"] >= 1
        assert (
            data["success_count"] + data["partial_success_count"] + data["failed_count"] <= data["total_runs"]
        )

        assert isinstance(data["success_rate"], (int, float))
        assert 0 < data["success_rate"] <= 100
        assert isinstance(data["avg_duration_ms"], (int, float)) and data["avg_duration_ms"] >= 0
        assert isinstance(data["total_rows_processed"], int) and data["total_rows_processed"] > 0
        assert isinstance(data["total_rows_quarantined"], int) and data["total_rows_quarantined"] >= 1
        assert isinstance(data["open_incidents"], int) and data["open_incidents"] >= 1

    def test_analytics_overview_supports_from_and_to_date_filters(self, seeded_client: Any) -> None:
        unfiltered = seeded_client.get("/api/v1/analytics/overview")
        assert unfiltered.status_code == 200
        baseline = unfiltered.json()

        # Far-future window should match zero runs
        empty_resp = seeded_client.get(
            "/api/v1/analytics/overview",
            params={
                "from": "2099-01-01T00:00:00Z",
                "to": "2099-12-31T23:59:59Z",
            },
        )
        assert empty_resp.status_code == 200
        empty_data = empty_resp.json()
        assert empty_data["total_runs"] == 0
        assert empty_data["success_count"] == 0
        assert empty_data["partial_success_count"] == 0
        assert empty_data["failed_count"] == 0
        assert empty_data["success_rate"] == 0
        assert empty_data["total_rows_processed"] == 0
        assert empty_data["total_rows_quarantined"] == 0

        # Wide window covering all historical runs should match baseline total_runs
        wide_resp = seeded_client.get(
            "/api/v1/analytics/overview",
            params={
                "from": "2000-01-01T00:00:00Z",
                "to": "2099-12-31T23:59:59Z",
            },
        )
        assert wide_resp.status_code == 200
        assert wide_resp.json()["total_runs"] == baseline["total_runs"]

        # Individual bound params ('from' only and 'to' only) must also be accepted
        from_only = seeded_client.get(
            "/api/v1/analytics/overview",
            params={"from": "2000-01-01T00:00:00Z"},
        )
        assert from_only.status_code == 200
        assert 0 <= from_only.json()["total_runs"] <= baseline["total_runs"]

        to_only = seeded_client.get(
            "/api/v1/analytics/overview",
            params={"to": "2099-12-31T23:59:59Z"},
        )
        assert to_only.status_code == 200
        assert 0 <= to_only.json()["total_runs"] <= baseline["total_runs"]
