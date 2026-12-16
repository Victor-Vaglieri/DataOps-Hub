"""Integration tests for Slice 1 idempotent seeding, overview SQL KPIs, and demo read APIs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from sqlalchemy import select

from tests.conftest import (
    TEST_ADMIN_EMAIL,
    TEST_ADMIN_PASSWORD,
    _clear_settings_cache,
    extract_items,
)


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


# =====================================================================
# Novos testes TDD RED — Slice 9 (Seed Relativo, Re-âncora, CLI, README)
# Estes testes exercitam funções/contratos que ainda não existem na
# implementação de produção e, portanto, devem falhar (RED) até a Slice 9
# ser implementada. Nenhum arquivo de produção é alterado por este bot QA.
# =====================================================================


class TestResolveSeedAnchorTime:
    """resolve_seed_anchor_time(anchor_time=None) — ancoragem relativa de datas."""

    def test_resolve_seed_anchor_time_with_explicit_naive_datetime(self):
        from app.services.seed_service import resolve_seed_anchor_time

        dt = datetime(2026, 11, 28, 12, 0, 0)
        result = resolve_seed_anchor_time(anchor_time=dt)
        assert result == datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)
        assert result.tzinfo is UTC

    def test_resolve_seed_anchor_time_with_explicit_aware_datetime_with_offset(self):
        from app.services.seed_service import resolve_seed_anchor_time

        dt = datetime(2026, 11, 28, 9, 0, 0, tzinfo=timezone(timedelta(hours=-3)))
        result = resolve_seed_anchor_time(anchor_time=dt)
        assert result == datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)

    def test_resolve_seed_anchor_time_from_env_returns_utc_exact(self, monkeypatch: pytest.MonkeyPatch):
        from app.services.seed_service import resolve_seed_anchor_time

        monkeypatch.setenv("SEED_ANCHOR_TIME", "2026-11-28T12:00:00Z")
        _clear_settings_cache()
        result = resolve_seed_anchor_time(anchor_time=None)
        assert result == datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)

    def test_resolve_seed_anchor_time_invalid_env_raises_valueerror(self, monkeypatch: pytest.MonkeyPatch):
        from app.services.seed_service import resolve_seed_anchor_time

        monkeypatch.setenv("SEED_ANCHOR_TIME", "not-a-date")
        _clear_settings_cache()
        with pytest.raises(ValueError):
            resolve_seed_anchor_time(anchor_time=None)

    def test_resolve_seed_anchor_time_no_env_returns_now_truncated_utc(self, monkeypatch: pytest.MonkeyPatch):
        from app.services.seed_service import resolve_seed_anchor_time

        monkeypatch.delenv("SEED_ANCHOR_TIME", raising=False)
        _clear_settings_cache()
        result = resolve_seed_anchor_time(anchor_time=None)
        assert result.tzinfo is UTC
        assert result.minute == 0
        assert result.second == 0
        assert result.microsecond == 0
        now = datetime.now(UTC)
        assert abs(result - now) <= timedelta(hours=1)

    def test_resolve_seed_anchor_time_from_env_with_explicit_offset(self, monkeypatch: pytest.MonkeyPatch):
        from app.services.seed_service import resolve_seed_anchor_time

        monkeypatch.setenv("SEED_ANCHOR_TIME", "2026-11-28T09:00:00-03:00")
        _clear_settings_cache()
        result = resolve_seed_anchor_time(anchor_time=None)
        assert result == datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)

    @pytest.mark.parametrize(
        "raw_value",
        [
            "2026-11-28",
            "20261128",
            "2026-W48-6",
            "2026-11-28T12:00:00",
            "2026-11-28 12:00:00Z",
            "2026-02-31T12:00:00Z",
        ],
    )
    def test_resolve_seed_anchor_time_rejects_loose_or_timezone_naive_env(
        self, monkeypatch: pytest.MonkeyPatch, raw_value: str
    ):
        from app.services.seed_service import resolve_seed_anchor_time

        monkeypatch.setenv("SEED_ANCHOR_TIME", raw_value)
        _clear_settings_cache()
        with pytest.raises(ValueError):
            resolve_seed_anchor_time(anchor_time=None)


class TestRelativeAnchorNewDatabase:
    """Ancoragem relativa em banco novo (SEED_ANCHOR_TIME ausente)."""

    def test_seed_demo_data_anchors_recent_runs_without_seed_anchor_time(
        self, db_session: Any, client: Any, monkeypatch: pytest.MonkeyPatch
    ):
        from app.services.seed_service import seed_demo_data

        monkeypatch.delenv("SEED_ANCHOR_TIME", raising=False)
        _clear_settings_cache()

        seed_demo_data(db_session)
        db_session.commit()

        seven_days_ago = (datetime.now(UTC) - timedelta(days=7)).isoformat()
        thirty_days_ago = (datetime.now(UTC) - timedelta(days=30)).isoformat()

        resp_7d = client.get("/api/v1/analytics/overview", params={"from": seven_days_ago})
        assert resp_7d.status_code == 200
        assert resp_7d.json()["total_runs"] >= 1, (
            f"Esperava total_runs >= 1 na janela 7d, got {resp_7d.json()['total_runs']}"
        )

        resp_30d = client.get("/api/v1/analytics/overview", params={"from": thirty_days_ago})
        assert resp_30d.status_code == 200
        assert resp_30d.json()["total_runs"] >= 1, (
            f"Esperava total_runs >= 1 na janela 30d, got {resp_30d.json()['total_runs']}"
        )


class TestIdempotencyStrictPreservedByDefault:
    """Idempotência estrita preservada por padrão (refresh_demo_dates=False)."""

    def test_seed_demo_data_anchor_time_idempotent_preserves_timestamps(self, db_session: Any):
        from app.services.seed_service import seed_demo_data

        t1 = datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)
        t2 = t1 + timedelta(days=20)

        seed_demo_data(db_session, anchor_time=t1)
        db_session.commit()
        counts_after_first = _snapshot_table_counts(db_session.get_bind())  # type: ignore[attr-defined]

        started_at_by_external_key: dict[str, Any] = {}
        from app.db.models import PipelineRun

        for run in db_session.scalars(select(PipelineRun)).all():
            started_at_by_external_key[run.external_key] = run.started_at

        result2 = seed_demo_data(db_session, anchor_time=t2)
        db_session.commit()
        counts_after_second = _snapshot_table_counts(db_session.get_bind())  # type: ignore[attr-defined]

        assert counts_after_second == counts_after_first, (
            "Rodar seed_demo_data duas vezes com anchor_time diferente não deve duplicar registros.\n"
            f"Após 1º: {counts_after_first}\nApós 2º: {counts_after_second}"
        )
        assert result2.get("updated_dates") == 0, (
            f"refresh_demo_dates=False deve retornar updated_dates==0, got {result2.get('updated_dates')}"
        )

        for run in db_session.scalars(select(PipelineRun)).all():
            original = started_at_by_external_key.get(run.external_key)
            assert original is not None, f"Run {run.external_key} não existia após a 1ª semeadura."
            assert run.started_at == original, (
                f"started_at do run {run.external_key} foi alterado: {original} -> {run.started_at}"
            )


class TestReanchorOptIn:
    """Re-âncora opt-in (refresh_demo_dates=True e POST /api/v1/admin/seed?refresh_dates=true)."""

    def test_reanchor_moves_demo_records_preserves_custom_records(
        self,
        db_session: Any,
        db_engine: Any,
        client: Any,
        admin_headers: dict[str, str],
        monkeypatch: pytest.MonkeyPatch,
    ):
        from app.db.models import Incident, Pipeline, PipelineRun
        from app.services.seed_service import seed_demo_data

        t1 = datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)
        custom_dt = datetime(2026, 12, 15, 10, 0, 0, tzinfo=UTC)

        # Semeia com t1
        seed_demo_data(db_session, anchor_time=t1)
        db_session.commit()

        pipeline = db_session.scalar(select(Pipeline).where(Pipeline.slug == "orders-ingestion-daily"))
        assert pipeline is not None, "Pipeline demo 'orders-ingestion-daily' deve existir após seed."

        # Adiciona 1 PipelineRun customizado (external_key=None)
        custom_run = PipelineRun(
            pipeline_id=pipeline.id,
            external_key=None,
            status="SUCCESS",
            trigger_type="manual",
            triggered_by=None,
            started_at=custom_dt,
            finished_at=custom_dt,
            duration_ms=100,
            rows_extracted=10,
            rows_processed=10,
            rows_loaded=10,
            rows_quarantined=0,
            error_summary=None,
        )
        db_session.add(custom_run)

        # Adiciona 1 Incident customizado (external_key=None)
        custom_incident = Incident(
            pipeline_id=pipeline.id,
            external_key=None,
            category="data_quality",
            title="Custom incident",
            description="Custom description",
            severity="medium",
            status="open",
            root_cause=None,
            opened_at=custom_dt,
            resolved_at=None,
            resolved_by=None,
        )
        db_session.add(custom_incident)
        db_session.commit()

        counts_before = _snapshot_table_counts(db_engine)

        custom_run_id = custom_run.id
        custom_incident_id = custom_incident.id
        custom_run_started_at = custom_run.started_at
        custom_incident_opened_at = custom_incident.opened_at

        # Modo Demo (sem auth) -> 401
        resp_demo = client.post("/api/v1/admin/seed?refresh_dates=true")
        assert resp_demo.status_code == 401, (
            f"Esperava 401 em modo demo sem auth, got {resp_demo.status_code}"
        )

        # Remove SEED_ANCHOR_TIME + limpa cache de settings
        monkeypatch.delenv("SEED_ANCHOR_TIME", raising=False)
        _clear_settings_cache()

        # Autenticado como Admin
        resp_admin = client.post("/api/v1/admin/seed?refresh_dates=true", headers=admin_headers)
        assert resp_admin.status_code == 200, (
            f"Esperava 200 autenticado como Admin, got {resp_admin.status_code}: {resp_admin.text}"
        )
        payload = resp_admin.json()
        assert payload.get("updated_dates", 0) >= 1, (
            f"Esperava updated_dates >= 1, got {payload.get('updated_dates')}"
        )

        # Zero duplicação de registros
        counts_after = _snapshot_table_counts(db_engine)
        assert counts_after == counts_before, (
            "Após re-âncora não deve haver duplicação de registros.\n"
            f"Antes: {counts_before}\nDepois: {counts_after}"
        )

        # GET /api/v1/analytics/overview?from=<7d_ago> retorna total_runs >= 1
        seven_days_ago = (datetime.now(UTC) - timedelta(days=7)).isoformat()
        resp_overview = client.get("/api/v1/analytics/overview", params={"from": seven_days_ago})
        assert resp_overview.status_code == 200
        assert resp_overview.json()["total_runs"] >= 1, (
            f"Esperava total_runs >= 1 na janela 7d após re-âncora, got {resp_overview.json()['total_runs']}"
        )

        # NÃO altera started_at nem opened_at dos registros customizados
        db_session.expire_all()
        run_after = db_session.get(PipelineRun, custom_run_id)
        incident_after = db_session.get(Incident, custom_incident_id)
        assert run_after is not None, "PipelineRun customizado deve continuar existindo."
        assert incident_after is not None, "Incident customizado deve continuar existindo."
        assert run_after.started_at == custom_run_started_at, (
            f"started_at do run customizado foi alterado: {custom_run_started_at} -> {run_after.started_at}"
        )
        assert incident_after.opened_at == custom_incident_opened_at, (
            "opened_at do incident customizado foi alterado: "
            f"{custom_incident_opened_at} -> {incident_after.opened_at}"
        )


class TestCliSeedServiceParsing:
    """CLI seed_service — helper de parsing de argumentos."""

    def test_parse_cli_args_no_arguments_returns_false(self):
        from app.services.seed_service import parse_cli_args

        args = parse_cli_args()
        assert args.refresh_dates is False

    def test_parse_cli_args_with_refresh_dates_returns_true(self):
        from app.services.seed_service import parse_cli_args

        args = parse_cli_args(["--refresh-dates"])
        assert args.refresh_dates is True


class TestReadmeSlice9Contract:
    """Contrato do README.md — Fase 2 documentada com evidências atualizadas."""

    def test_readme_documents_phase2_slice9_and_updated_evidence(self, repo_root: Any):
        readme_path = repo_root / "README.md"
        assert readme_path.is_file(), "README.md deve existir na raiz do repositório."
        content = readme_path.read_text(encoding="utf-8")

        required_tokens = (
            "Slice 6",
            "Slice 7",
            "Slice 9",
            "openpyxl",
            "excel_reader.py",
            "postgres_reader.py",
            "0006_slice6_excel_connector",
            "SEED_ANCHOR_TIME",
        )
        for token in required_tokens:
            assert token in content, f"README.md deve conter o token obrigatório '{token}'."

        # Não deve manter "350 passed" como a única contagem final desatualizada.
        assert "350 passed" not in content
