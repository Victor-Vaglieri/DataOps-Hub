"""TDD RED — Slice 7 Conector PostgreSQL Externo Somente Leitura (API de Fontes + Pipeline E2E).

Contratos a cobrir (todos ainda ausentes na implementação de produção):
- CRUD Admin vs Demo para source_type="postgres" (POST/PATCH/GET, upload-csv/excel 400).
- POST /api/v1/sources/{id}/test: sucesso, DNS rebinding 169.254.169.254 (422, blocked),
  falha transitória OperationalError (502), falha permanente InvalidPassword (422).
- Pipeline E2E: extração 2 chunks via cursor server-side -> Pandera quarantine_partial ->
  PARTIAL_SUCCESS, DatasetProcessedRecord, QuarantineRecord, Incident,
  GET /api/v1/runs/{run_id}/processed-sample.
- Falha transitória na extração -> retry (PENDING, não DEAD) sem vazar credenciais.
- DNS rebinding para IP privado na extração -> falha permanente (DEAD/FAILED) com SSRFBlockedError sanitizado.

Todos os testes rodam 100% offline sobre SQLite mockando socket.getaddrinfo e psycopg.connect,
exceto 1 teste opcional marcado com skipif que exige TEST_DATABASE_URL em postgres.
"""

from __future__ import annotations

import base64
import ipaddress
import socket
import uuid
from collections import namedtuple
from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock

import pytest

try:  # psycopg[binary] é dependência declarada
    import psycopg
    from psycopg import errors as pg_errors
except ModuleNotFoundError:  # pragma: no cover
    psycopg = None  # type: ignore[assignment]
    pg_errors = None  # type: ignore[assignment]

from tests.conftest import _clear_settings_cache

PUBLIC_IP = "93.184.216.34"
PUBLIC_HOST = "db.external.example"
TEST_ENCRYPTION_KEY = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode("ascii")

SECRET_PASSWORD = "SuperSecretPgPassword!99"
SECRET_USERNAME = "ro_reader"

ColumnDesc = namedtuple("ColumnDesc", ["name"])

_DEFAULT_CREDS: Any = object()


@pytest.fixture(autouse=True)
def _configure_slice7_encryption_env(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """Idêntico a test_excel_sources_api.py: CREDENTIALS_ENCRYPTION_KEY (32 bytes base64) + versão."""
    monkeypatch.setenv("CREDENTIALS_ENCRYPTION_KEY", TEST_ENCRYPTION_KEY)
    monkeypatch.setenv("CREDENTIALS_KEY_VERSION", "1")
    _clear_settings_cache()
    yield
    _clear_settings_cache()


def _make_addrinfo(ip_str: str, port: int = 5432) -> tuple[Any, ...]:
    ip_obj = ipaddress.ip_address(ip_str)
    if ip_obj.version == 4:
        return (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip_str, port))
    return (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip_str, port, 0, 0))


@pytest.fixture()
def mock_dns(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    host_map: dict[str, list[str]] = {
        PUBLIC_HOST: [PUBLIC_IP],
        "internal.evil.example": ["127.0.0.1"],
        "metadata.evil.example": ["169.254.169.254"],
        "localhost": ["127.0.0.1", "::1"],
        "dual.example": [PUBLIC_IP, "10.0.0.5"],
    }

    def _fake_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        normalized = str(host).strip("[]").lower()
        resolved_port = int(port) if isinstance(port, (int, str)) and str(port).isdigit() else 5432
        if normalized in host_map:
            ips = host_map[normalized]
            if not ips:
                raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
            return [_make_addrinfo(ip, resolved_port) for ip in ips]
        try:
            ipaddress.ip_address(normalized)
        except ValueError as exc:
            raise socket.gaierror(socket.EAI_NONAME, f"Unmocked host: {normalized}") from exc
        return [_make_addrinfo(normalized, resolved_port)]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)
    return host_map


def _make_mock_cursor(
    *,
    description: list[Any] | None = None,
    fetchmany_side_effect: list[list[tuple[Any, ...]]] | None = None,
    execute_side_effect: Any = None,
) -> MagicMock:
    """Mock de cursor compatível com `with conn.cursor(name=...) as cur:`."""
    cur = MagicMock()
    cur.__enter__.return_value = cur
    cur.__exit__.return_value = None
    if description is not None:
        cur.description = description
    if fetchmany_side_effect is not None:
        cur.fetchmany.side_effect = fetchmany_side_effect
    if execute_side_effect is not None:
        cur.execute.side_effect = execute_side_effect
    cur.__iter__ = lambda self: iter([])
    return cur


def _mock_psycopg_connect_ok(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mocka psycopg.connect retornando conexão/cursor com inspeção OK."""
    import psycopg as pg_mod

    def _connect(*args, **kwargs):
        conn = MagicMock()
        conn.autocommit = False
        conn.cursor.return_value = _make_mock_cursor(
            description=[ColumnDesc("id"), ColumnDesc("name"), ColumnDesc("amount")],
            fetchmany_side_effect=[[(1, "ord-1", 10.0), (2, "ord-2", 20.0)], []],
        )
        return conn

    monkeypatch.setattr(pg_mod, "connect", _connect)


def _mock_psycopg_connect_operational_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psycopg as pg_mod

    def _connect(*args, **kwargs):
        raise pg_errors.OperationalError(  # type: ignore[attr-defined]
            f"connection failed password={SECRET_PASSWORD} user={SECRET_USERNAME}"
        )

    monkeypatch.setattr(pg_mod, "connect", _connect)


def _mock_psycopg_connect_invalid_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psycopg as pg_mod

    def _connect(*args, **kwargs):
        raise pg_errors.InvalidPassword(  # type: ignore[attr-defined]
            f"auth failed for user={SECRET_USERNAME}"
        )

    monkeypatch.setattr(pg_mod, "connect", _connect)


def _create_postgres_source(
    seeded_client: Any,
    admin_headers: dict[str, str],
    *,
    name: str = "Postgres Orders Source",
    host: str = PUBLIC_HOST,
    port: int = 5432,
    database: str = "analytics",
    schema: str = "public",
    table: str = "orders",
    sslmode: str = "require",
    credentials: Any = _DEFAULT_CREDS,
    config_extra: dict[str, Any] | None = None,
) -> Any:
    config: dict[str, Any] = {
        "host": host,
        "port": port,
        "database": database,
        "schema": schema,
        "table": table,
        "sslmode": sslmode,
    }
    if config_extra:
        config.update(config_extra)
    if credentials is _DEFAULT_CREDS:
        credentials_payload = {"username": SECRET_USERNAME, "password": SECRET_PASSWORD}
    else:
        credentials_payload = credentials
    resp = seeded_client.post(
        "/api/v1/sources",
        headers=admin_headers,
        json={
            "name": name,
            "source_type": "postgres",
            "config": config,
            "credentials": credentials_payload,
        },
    )
    return resp


# ---------------------------------------------------------------------------
# CRUD Admin vs Demo
# ---------------------------------------------------------------------------


class TestPostgresSourceCrudAdminVsDemo:
    def test_demo_mode_post_sources_returns_401(
        self, seeded_client: Any, mock_dns: dict[str, list[str]]
    ) -> None:
        seeded_client.cookies.clear()
        resp = seeded_client.post(
            "/api/v1/sources",
            json={
                "name": "Demo Postgres",
                "source_type": "postgres",
                "config": {
                    "host": PUBLIC_HOST,
                    "port": 5432,
                    "database": "db",
                    "schema": "public",
                    "table": "t",
                },
                "credentials": {"username": "u", "password": "p"},
            },
        )
        assert resp.status_code == 401, resp.text

    def test_admin_creates_postgres_source_201_no_secret_leak(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
    ) -> None:
        resp = _create_postgres_source(seeded_client, admin_headers)
        assert resp.status_code == 201, resp.text
        created = resp.json()
        source_id = created["id"]

        assert created["source_type"] == "postgres"
        assert created["has_credentials"] is True
        assert sorted(created["credential_keys"]) == ["password", "username"]

        for text in (resp.text,):
            assert SECRET_PASSWORD not in text
            assert SECRET_USERNAME not in text

        list_resp = seeded_client.get("/api/v1/sources", headers=admin_headers)
        detail_resp = seeded_client.get(f"/api/v1/sources/{source_id}", headers=admin_headers)
        assert list_resp.status_code == 200
        assert detail_resp.status_code == 200
        for text in (list_resp.text, detail_resp.text):
            assert SECRET_PASSWORD not in text
            assert SECRET_USERNAME not in text

    @pytest.mark.parametrize("blocked_host", ["127.0.0.1", "169.254.169.254", "10.0.0.1"])
    def test_create_rejects_ssrf_hosts_422(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
        blocked_host: str,
    ) -> None:
        resp = _create_postgres_source(seeded_client, admin_headers, host=blocked_host)
        assert resp.status_code == 422, f"{blocked_host}: expected 422, got {resp.status_code}: {resp.text}"

    def test_create_rejects_self_connection_to_internal_database_url(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("DATABASE_URL", f"postgresql+psycopg://u:p@{PUBLIC_HOST}:5432/dataops_hub")
        _clear_settings_cache()
        resp = _create_postgres_source(
            seeded_client, admin_headers, host=PUBLIC_HOST, port=5432, database="dataops_hub"
        )
        assert resp.status_code == 422, resp.text

    def test_create_rejects_disallowed_port_422(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
    ) -> None:
        resp = _create_postgres_source(seeded_client, admin_headers, port=6379)
        assert resp.status_code == 422, resp.text

    def test_create_rejects_sslmode_disable_422(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
    ) -> None:
        resp = _create_postgres_source(seeded_client, admin_headers, sslmode="disable")
        assert resp.status_code == 422, resp.text

    @pytest.mark.parametrize("forbidden_key", ["password", "username", "dsn", "query", "sql"])
    def test_create_rejects_forbidden_config_keys_422(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
        forbidden_key: str,
    ) -> None:
        resp = _create_postgres_source(seeded_client, admin_headers, config_extra={forbidden_key: "value"})
        assert resp.status_code == 422, f"{forbidden_key}: expected 422, got {resp.status_code}: {resp.text}"

    @pytest.mark.parametrize("bad_schema_table", ["pg_catalog", "orders; DROP TABLE x"])
    def test_create_rejects_invalid_schema_or_table_422(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
        bad_schema_table: str,
    ) -> None:
        resp = _create_postgres_source(seeded_client, admin_headers, schema=bad_schema_table)
        assert resp.status_code == 422, resp.text
        resp2 = _create_postgres_source(seeded_client, admin_headers, table=bad_schema_table)
        assert resp2.status_code == 422, resp2.text

    def test_create_rejects_missing_credentials_422(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
    ) -> None:
        resp = _create_postgres_source(seeded_client, admin_headers, credentials=None)
        assert resp.status_code == 422, resp.text

    def test_create_rejects_missing_username_or_password_422(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
    ) -> None:
        resp = _create_postgres_source(
            seeded_client, admin_headers, credentials={"username": SECRET_USERNAME}
        )
        assert resp.status_code == 422, resp.text
        resp2 = _create_postgres_source(
            seeded_client, admin_headers, credentials={"password": SECRET_PASSWORD}
        )
        assert resp2.status_code == 422, resp2.text


class TestPostgresSourcePatch:
    def test_patch_config_without_credentials_keeps_encrypted_credentials(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
    ) -> None:
        resp = _create_postgres_source(seeded_client, admin_headers)
        assert resp.status_code == 201
        source_id = resp.json()["id"]

        update_resp = seeded_client.patch(
            f"/api/v1/sources/{source_id}",
            headers=admin_headers,
            json={"config": {"table": "orders_archive"}},
        )
        assert update_resp.status_code == 200, update_resp.text
        assert update_resp.json()["has_credentials"] is True
        assert sorted(update_resp.json()["credential_keys"]) == ["password", "username"]
        assert SECRET_PASSWORD not in update_resp.text
        assert SECRET_USERNAME not in update_resp.text

    @pytest.mark.parametrize("bad_value", ["169.254.169.254", "disable"])
    def test_patch_rejects_ssrf_host_or_sslmode_disable_422(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
        bad_value: str,
    ) -> None:
        resp = _create_postgres_source(seeded_client, admin_headers)
        assert resp.status_code == 201
        source_id = resp.json()["id"]

        if bad_value == "disable":
            update_resp = seeded_client.patch(
                f"/api/v1/sources/{source_id}",
                headers=admin_headers,
                json={"config": {"sslmode": "disable"}},
            )
        else:
            update_resp = seeded_client.patch(
                f"/api/v1/sources/{source_id}",
                headers=admin_headers,
                json={"config": {"host": bad_value}},
            )
        assert update_resp.status_code == 422, update_resp.text

    def test_patch_credentials_empty_dict_returns_422(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
    ) -> None:
        resp = _create_postgres_source(seeded_client, admin_headers)
        assert resp.status_code == 201
        source_id = resp.json()["id"]

        update_resp = seeded_client.patch(
            f"/api/v1/sources/{source_id}",
            headers=admin_headers,
            json={"credentials": {}},
        )
        assert update_resp.status_code == 422, update_resp.text

    def test_patch_rotate_credentials_returns_200_no_leak(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
    ) -> None:
        resp = _create_postgres_source(seeded_client, admin_headers)
        assert resp.status_code == 201
        source_id = resp.json()["id"]

        rotated = {"username": "ro_reader_v2", "password": "N3wS3cr3t!#2026"}
        update_resp = seeded_client.patch(
            f"/api/v1/sources/{source_id}",
            headers=admin_headers,
            json={"credentials": rotated},
        )
        assert update_resp.status_code == 200, update_resp.text
        assert SECRET_PASSWORD not in update_resp.text
        assert SECRET_USERNAME not in update_resp.text
        assert rotated["password"] not in update_resp.text


class TestPostgresSourceUploadEndpoints:
    def test_upload_csv_to_postgres_source_returns_400(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
    ) -> None:
        resp = _create_postgres_source(seeded_client, admin_headers)
        assert resp.status_code == 201
        source_id = resp.json()["id"]

        upload_resp = seeded_client.post(
            f"/api/v1/sources/{source_id}/upload-csv",
            headers=admin_headers,
            files={"file": ("orders.csv", b"order_id\n1\n", "text/csv")},
        )
        assert upload_resp.status_code == 400, upload_resp.text

    def test_upload_excel_to_postgres_source_returns_400(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
    ) -> None:
        resp = _create_postgres_source(seeded_client, admin_headers)
        assert resp.status_code == 201
        source_id = resp.json()["id"]

        upload_resp = seeded_client.post(
            f"/api/v1/sources/{source_id}/upload-excel",
            headers=admin_headers,
            files={
                "file": (
                    "orders.xlsx",
                    b"PK\x03\x04",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert upload_resp.status_code == 400, upload_resp.text


# ---------------------------------------------------------------------------
# POST /api/v1/sources/{id}/test
# ---------------------------------------------------------------------------


class TestPostgresSourceTestEndpoint:
    def test_test_requires_admin_demo_mode_401(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
    ) -> None:
        resp = _create_postgres_source(seeded_client, admin_headers)
        assert resp.status_code == 201, resp.text
        source_id = resp.json()["id"]

        seeded_client.cookies.clear()
        test_resp = seeded_client.post(f"/api/v1/sources/{source_id}/test")
        assert test_resp.status_code == 401, test_resp.text

    def test_test_success_200_persists_ok_no_secret_leak(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        resp = _create_postgres_source(seeded_client, admin_headers)
        assert resp.status_code == 201, resp.text
        source_id = resp.json()["id"]
        _mock_psycopg_connect_ok(monkeypatch)

        test_resp = seeded_client.post(f"/api/v1/sources/{source_id}/test", headers=admin_headers)
        assert test_resp.status_code == 200, test_resp.text
        payload = test_resp.json()
        assert payload["status"] == "ok"
        assert payload["last_test_status"] == "ok"
        assert payload["source_type"] == "postgres"
        assert "schema_name" in payload
        assert "table_name" in payload
        assert isinstance(payload["columns"], list)
        assert isinstance(payload["sample_row_count"], int)
        assert isinstance(payload["dtypes"], dict)
        assert SECRET_PASSWORD not in test_resp.text
        assert SECRET_USERNAME not in test_resp.text

        refreshed = seeded_client.get(f"/api/v1/sources/{source_id}", headers=admin_headers).json()
        assert refreshed["last_test_status"] == "ok"

    def test_test_dns_rebinding_to_169_254_169_254_returns_422_blocked_no_connect(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        resp = _create_postgres_source(seeded_client, admin_headers)
        assert resp.status_code == 201, resp.text
        source_id = resp.json()["id"]

        # Fonte criada com PUBLIC_HOST -> [PUBLIC_IP] (201). Só depois rebind para IP de metadata.
        mock_dns[PUBLIC_HOST] = ["169.254.169.254"]

        connect_called = False

        def _connect(*args, **kwargs):
            nonlocal connect_called
            connect_called = True
            return MagicMock()

        import psycopg as pg_mod

        monkeypatch.setattr(pg_mod, "connect", _connect)

        test_resp = seeded_client.post(f"/api/v1/sources/{source_id}/test", headers=admin_headers)
        assert test_resp.status_code == 422, test_resp.text
        assert connect_called is False, "psycopg.connect não deve ser chamado após DNS rebinding bloqueado"

        refreshed = seeded_client.get(f"/api/v1/sources/{source_id}", headers=admin_headers).json()
        assert refreshed["last_test_status"] == "blocked"

    def test_test_transient_operational_error_502_persists_error_no_secret(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        resp = _create_postgres_source(seeded_client, admin_headers)
        assert resp.status_code == 201, resp.text
        source_id = resp.json()["id"]
        _mock_psycopg_connect_operational_error(monkeypatch)

        test_resp = seeded_client.post(f"/api/v1/sources/{source_id}/test", headers=admin_headers)
        assert test_resp.status_code == 502, test_resp.text
        assert SECRET_PASSWORD not in test_resp.text
        assert SECRET_USERNAME not in test_resp.text

        refreshed = seeded_client.get(f"/api/v1/sources/{source_id}", headers=admin_headers).json()
        assert refreshed["last_test_status"] == "error"

    def test_test_permanent_invalid_password_422_persists_error_no_secret(
        self,
        seeded_client: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        resp = _create_postgres_source(seeded_client, admin_headers)
        assert resp.status_code == 201, resp.text
        source_id = resp.json()["id"]
        _mock_psycopg_connect_invalid_password(monkeypatch)

        test_resp = seeded_client.post(f"/api/v1/sources/{source_id}/test", headers=admin_headers)
        assert test_resp.status_code == 422, test_resp.text
        assert SECRET_PASSWORD not in test_resp.text
        assert SECRET_USERNAME not in test_resp.text

        refreshed = seeded_client.get(f"/api/v1/sources/{source_id}", headers=admin_headers).json()
        assert refreshed["last_test_status"] == "error"


# ---------------------------------------------------------------------------
# Pipeline E2E sobre fonte postgres
# ---------------------------------------------------------------------------


class TestPostgresPipelineE2E:
    def _create_pipeline(self, seeded_client: Any, admin_headers: dict[str, str], source_id: str) -> str:
        resp = seeded_client.post(
            "/api/v1/pipelines",
            headers=admin_headers,
            json={
                "name": "Postgres Orders E2E Pipeline",
                "description": "Slice 7 Postgres E2E quality pipeline",
                "source_id": source_id,
                "target_dataset": "postgres_orders_e2e_ds",
                "expected_schema_json": {
                    "columns": {
                        "id": {"type": "int", "nullable": False, "required": True},
                        "name": {"type": "str", "nullable": False, "required": True},
                        "amount": {"type": "float", "nullable": False, "required": True},
                    }
                },
                "transform_rules_json": {"record_key_fields": ["id"]},
                "quality_rules_json": {
                    "not_null": ["id", "name", "amount"],
                    "unique_keys": ["id"],
                    "formats": {},
                    "consistency": [{"column": "amount", "op": "gt", "value": 0}],
                    "failure_policy": "quarantine_partial",
                    "max_error_ratio": 1.0,
                },
                "schedule_type": "manual",
                "is_active": True,
            },
        )
        assert resp.status_code == 201, resp.text
        return str(resp.json()["id"])

    def _trigger_run(
        self, seeded_client: Any, admin_headers: dict[str, str], pipeline_id: str
    ) -> tuple[str, str]:
        trig = seeded_client.post(
            f"/api/v1/pipelines/{pipeline_id}/trigger",
            headers=admin_headers,
        )
        assert trig.status_code == 202, trig.text
        body = trig.json()
        return str(body["run_id"]), str(body["job_id"])

    def test_e2e_partial_success_quarantine_incident_and_processed_sample(
        self,
        seeded_client: Any,
        seeded_db: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from app.worker.executor import execute_job
        from app.worker.queue import claim_next_job

        source_resp = _create_postgres_source(seeded_client, admin_headers)
        assert source_resp.status_code == 201
        source_id = source_resp.json()["id"]

        def _fake_connect(*args, **kwargs):
            conn = MagicMock()
            conn.autocommit = False

            def _cursor(name=None, **k):
                return _make_mock_cursor(
                    description=[ColumnDesc("id"), ColumnDesc("name"), ColumnDesc("amount")],
                    fetchmany_side_effect=[
                        [(1, "ord-1", 10.0), (2, "ord-2", 20.0)],
                        [(3, "ord-3", 30.0), (4, "invalid", -5.0)],
                        [],
                    ],
                )

            conn.cursor = _cursor
            return conn

        import psycopg as pg_mod

        monkeypatch.setattr(pg_mod, "connect", _fake_connect)

        pipeline_id = self._create_pipeline(seeded_client, admin_headers, source_id)
        run_id, job_id = self._trigger_run(seeded_client, admin_headers, pipeline_id)

        claimed = claim_next_job(seeded_db, "worker-postgres-e2e", lease_seconds=60)
        assert claimed is not None and str(claimed.id) == job_id
        execute_job(seeded_db, claimed, "worker-postgres-e2e")
        seeded_db.commit()

        import sqlalchemy as sa

        from app.db.models import (
            DatasetProcessedRecord,
            Incident,
            PipelineRun,
            QualityReport,
            QuarantineRecord,
        )

        run_row = seeded_db.get(PipelineRun, uuid.UUID(run_id))
        assert run_row is not None
        assert run_row.status == "PARTIAL_SUCCESS", f"Expected PARTIAL_SUCCESS, got {run_row.status}"

        proc_rows = list(
            seeded_db.scalars(
                sa.select(DatasetProcessedRecord)
                .where(DatasetProcessedRecord.pipeline_run_id == run_row.id)
                .order_by(DatasetProcessedRecord.row_number.asc())
            ).all()
        )
        assert len(proc_rows) == 3

        quarantine_rows = list(
            seeded_db.scalars(
                sa.select(QuarantineRecord)
                .where(QuarantineRecord.pipeline_run_id == run_row.id)
                .order_by(QuarantineRecord.row_number.asc())
            ).all()
        )
        assert len(quarantine_rows) == 1

        quality_row = seeded_db.scalar(
            sa.select(QualityReport).where(QualityReport.pipeline_run_id == run_row.id)
        )
        assert quality_row is not None

        incidents = list(
            seeded_db.scalars(sa.select(Incident).where(Incident.pipeline_run_id == run_row.id)).all()
        )
        assert len(incidents) >= 1
        assert all(inc.status == "open" for inc in incidents)

        sample_resp = seeded_client.get(f"/api/v1/runs/{run_id}/processed-sample", headers=admin_headers)
        assert sample_resp.status_code == 200, sample_resp.text

    def test_e2e_transient_operational_error_retries_pending_not_dead(
        self,
        seeded_client: Any,
        seeded_db: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from app.worker.executor import execute_job
        from app.worker.queue import claim_next_job

        source_resp = _create_postgres_source(seeded_client, admin_headers)
        assert source_resp.status_code == 201
        source_id = source_resp.json()["id"]

        attempts = {"n": 0}

        def _fake_connect(*args, **kwargs):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise pg_errors.OperationalError(  # type: ignore[attr-defined]
                    f"connection failed password={SECRET_PASSWORD} user={SECRET_USERNAME}"
                )
            conn = MagicMock()
            conn.autocommit = False
            conn.cursor.return_value = _make_mock_cursor(description=[], fetchmany_side_effect=[[]])
            return conn

        import psycopg as pg_mod

        monkeypatch.setattr(pg_mod, "connect", _fake_connect)

        pipeline_id = self._create_pipeline(seeded_client, admin_headers, source_id)
        run_id, job_id = self._trigger_run(seeded_client, admin_headers, pipeline_id)

        claimed = claim_next_job(seeded_db, "worker-postgres-retry", lease_seconds=60)
        assert claimed is not None
        execute_job(seeded_db, claimed, "worker-postgres-retry")
        seeded_db.commit()

        import sqlalchemy as sa

        from app.db.models import JobQueue, PipelineRun, RunLog

        refreshed_job = seeded_db.get(JobQueue, uuid.UUID(job_id))
        run_row = seeded_db.get(PipelineRun, uuid.UUID(run_id))
        assert run_row.status == "PENDING", f"Expected PENDING, got {run_row.status}"
        assert refreshed_job.status == "QUEUED", f"Expected QUEUED, got {refreshed_job.status}"
        assert SECRET_PASSWORD not in (refreshed_job.last_error or "")
        assert SECRET_USERNAME not in (refreshed_job.last_error or "")
        logs = list(seeded_db.scalars(sa.select(RunLog).where(RunLog.pipeline_run_id == run_row.id)).all())
        combined = "\n".join(str(log.message) for log in logs)
        assert SECRET_PASSWORD not in combined
        assert SECRET_USERNAME not in combined

    def test_e2e_dns_rebinding_private_ip_permanent_dead_failed_no_secret(
        self,
        seeded_client: Any,
        seeded_db: Any,
        admin_headers: dict[str, str],
        mock_dns: dict[str, list[str]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from app.worker.executor import execute_job
        from app.worker.queue import claim_next_job

        # Fonte criada com PUBLIC_HOST -> [PUBLIC_IP] (201). Só depois rebind para IP privado.
        source_resp = _create_postgres_source(seeded_client, admin_headers)
        assert source_resp.status_code == 201
        source_id = source_resp.json()["id"]

        mock_dns[PUBLIC_HOST] = ["10.0.0.1"]

        def _fake_connect(*args, **kwargs):
            raise pg_errors.OperationalError("connection timed out")  # type: ignore[attr-defined]

        import psycopg as pg_mod

        monkeypatch.setattr(pg_mod, "connect", _fake_connect)

        pipeline_id = self._create_pipeline(seeded_client, admin_headers, source_id)
        run_id, job_id = self._trigger_run(seeded_client, admin_headers, pipeline_id)

        claimed = claim_next_job(seeded_db, "worker-postgres-dead", lease_seconds=60)
        assert claimed is not None
        execute_job(seeded_db, claimed, "worker-postgres-dead")
        seeded_db.commit()

        from app.db.models import JobQueue, PipelineRun

        refreshed_job = seeded_db.get(JobQueue, uuid.UUID(job_id))
        run_row = seeded_db.get(PipelineRun, uuid.UUID(run_id))
        assert run_row.status == "FAILED", f"Expected FAILED, got {run_row.status}"
        assert refreshed_job.status == "DEAD", f"Expected DEAD, got {refreshed_job.status}"
        summary = refreshed_job.last_error or ""
        assert SECRET_PASSWORD not in summary
        assert SECRET_USERNAME not in summary
        assert "password" not in summary.lower()
