"""TDD RED — Slice 7 Conector PostgreSQL Externo Somente Leitura (app.engine.postgres_reader).

Contratos a cobrir (todos ainda ausentes na implementação de produção):
- app.core.ssrf.validate_tcp_target / ValidatedTcpTarget: validação anti-SSRF de host/port TCP.
- app.engine.postgres_reader: constantes, exceções, tipos, parse_postgres_config,
  extract_postgres_credentials, build_postgres_select_query, open_readonly_postgres_connection,
  inspect_postgres_source, iter_postgres_chunks.
- Despacho em app.engine.connectors.extract_source_chunks para source_type="postgres".
- Classificação e sanitização em app.worker.executor (_is_permanent_error, sanitize_execution_error).
- Teste condicional PostgreSQL 16 real (psycopg.errors.ReadOnlySqlTransaction).

Todos os testes rodam 100% offline sobre SQLite mockando socket.getaddrinfo e psycopg.connect,
exceto 1 teste opcional marcado com skipif que exige TEST_DATABASE_URL em postgres.
"""

from __future__ import annotations

import base64
import importlib
import ipaddress
import os
import socket
import time
from collections import namedtuple
from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock

import pytest

try:  # psycopg[binary] é dependência declarada; pode não estar instalado antes do pip install -e .[dev]
    import psycopg
    from psycopg import errors as pg_errors
except ModuleNotFoundError:  # pragma: no cover - esperado antes da instalação do venv
    psycopg = None  # type: ignore[assignment]
    pg_errors = None  # type: ignore[assignment]

from tests.conftest import _clear_settings_cache

PUBLIC_IP = "93.184.216.34"
PUBLIC_HOST = "db.external.example"
ALLOWED_PORTS = frozenset({5432, 5433, 6432, 6543})

TEST_ENCRYPTION_KEY = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode("ascii")

ColumnDesc = namedtuple("ColumnDesc", ["name"])


@pytest.fixture(autouse=True)
def _configure_slice7_encryption_env(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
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
    """Mock determinístico de socket.getaddrinfo para hosts públicos e internos."""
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


# ---------------------------------------------------------------------------
# 1. app.core.ssrf.validate_tcp_target / ValidatedTcpTarget
# ---------------------------------------------------------------------------


def _import_ssrf() -> Any:
    return __import__("app.core.ssrf", fromlist=["*"])


class TestValidateTcpTarget:
    def test_module_exposes_validate_tcp_target(self) -> None:
        ssrf = _import_ssrf()
        assert hasattr(ssrf, "validate_tcp_target"), "validate_tcp_target ausente em app.core.ssrf"
        assert hasattr(ssrf, "ValidatedTcpTarget"), "ValidatedTcpTarget ausente em app.core.ssrf"
        assert hasattr(ssrf, "SSRFBlockedError"), "SSRFBlockedError ausente em app.core.ssrf"

    def test_accepts_public_ip_and_allowed_ports(self, mock_dns: dict[str, list[str]]) -> None:
        ssrf = _import_ssrf()
        for port in ALLOWED_PORTS:
            target = ssrf.validate_tcp_target(PUBLIC_HOST, port, allowed_ports=ALLOWED_PORTS)
            assert target.hostname == PUBLIC_HOST
            assert target.port == port
            assert target.primary_ip == PUBLIC_IP
            assert PUBLIC_IP in target.resolved_ips

    def test_accepts_public_ip_literal(self, mock_dns: dict[str, list[str]]) -> None:
        ssrf = _import_ssrf()
        target = ssrf.validate_tcp_target(PUBLIC_IP, 5432, allowed_ports=ALLOWED_PORTS)
        assert target.hostname == PUBLIC_IP
        assert target.resolved_ips == (PUBLIC_IP,)
        assert target.primary_ip == PUBLIC_IP

    @pytest.mark.parametrize(
        "blocked_host",
        [
            "127.0.0.1",
            "localhost",
            "sub.localhost",
            "10.0.0.1",
            "172.16.0.1",
            "192.168.1.1",
            "169.254.169.254",
            "100.64.0.1",
            "::1",
            "0.0.0.0",
            "[::1]",
        ],
    )
    def test_blocks_private_loopback_linklocal_hosts(
        self, mock_dns: dict[str, list[str]], blocked_host: str
    ) -> None:
        ssrf = _import_ssrf()
        with pytest.raises(ssrf.SSRFBlockedError):
            ssrf.validate_tcp_target(blocked_host, 5432, allowed_ports=ALLOWED_PORTS)

    def test_blocks_ipv4_mapped_loopback_and_metadata(self, mock_dns: dict[str, list[str]]) -> None:
        ssrf = _import_ssrf()
        with pytest.raises(ssrf.SSRFBlockedError):
            ssrf.validate_tcp_target("::ffff:127.0.0.1", 5432, allowed_ports=ALLOWED_PORTS)
        with pytest.raises(ssrf.SSRFBlockedError):
            ssrf.validate_tcp_target("::ffff:169.254.169.254", 5432, allowed_ports=ALLOWED_PORTS)

    def test_blocks_dual_homed_dns_when_any_ip_is_private(self, mock_dns: dict[str, list[str]]) -> None:
        ssrf = _import_ssrf()
        with pytest.raises(ssrf.SSRFBlockedError):
            ssrf.validate_tcp_target("dual.example", 5432, allowed_ports=ALLOWED_PORTS)

    @pytest.mark.parametrize("blocked_port", [22, 80, 6379, 8080])
    def test_blocks_ports_outside_allowed_ports(
        self, mock_dns: dict[str, list[str]], blocked_port: int
    ) -> None:
        ssrf = _import_ssrf()
        with pytest.raises(ssrf.SSRFBlockedError):
            ssrf.validate_tcp_target(PUBLIC_HOST, blocked_port, allowed_ports=ALLOWED_PORTS)

    def test_blocks_bool_port(self, mock_dns: dict[str, list[str]]) -> None:
        ssrf = _import_ssrf()
        with pytest.raises(ssrf.SSRFBlockedError):
            ssrf.validate_tcp_target(PUBLIC_HOST, True, allowed_ports=ALLOWED_PORTS)  # type: ignore[arg-type]

    @pytest.mark.parametrize("bad_port", [0, -1, 65536, 70000])
    def test_blocks_port_outside_1_65535(self, mock_dns: dict[str, list[str]], bad_port: int) -> None:
        ssrf = _import_ssrf()
        with pytest.raises(ssrf.SSRFBlockedError):
            ssrf.validate_tcp_target(PUBLIC_HOST, bad_port, allowed_ports=ALLOWED_PORTS)

    @pytest.mark.parametrize(
        "bad_host",
        [
            "a.com,b.com",
            "93.184.216.34 sslmode=disable",
            "user@host.com",
            "host\nfoo",
            "host=bar",
            "host/path",
        ],
    )
    def test_rejects_control_and_libpq_injection_hosts(
        self, mock_dns: dict[str, list[str]], bad_host: str
    ) -> None:
        ssrf = _import_ssrf()
        with pytest.raises(ssrf.SSRFBlockedError):
            ssrf.validate_tcp_target(bad_host, 5432, allowed_ports=ALLOWED_PORTS)

    def test_raises_stdlib_timeouterror_on_dns_timeout(self, monkeypatch: pytest.MonkeyPatch) -> None:
        ssrf = _import_ssrf()

        def _slow_getaddrinfo(*args, **kwargs):
            time.sleep(0.5)
            return []

        monkeypatch.setattr(socket, "getaddrinfo", _slow_getaddrinfo)
        with pytest.raises(TimeoutError):
            ssrf.validate_tcp_target(PUBLIC_HOST, 5432, allowed_ports=ALLOWED_PORTS, dns_timeout_s=0.05)


# ---------------------------------------------------------------------------
# 2. app.engine.postgres_reader — constantes, exceções e tipos
# ---------------------------------------------------------------------------


def _import_postgres_reader() -> Any:
    return importlib.import_module("app.engine.postgres_reader")


class TestPostgresReaderConstantsAndTypes:
    def test_module_exposes_all_constants(self) -> None:
        mod = _import_postgres_reader()
        assert mod.DEFAULT_POSTGRES_PORT == 5432
        assert mod.ALLOWED_POSTGRES_PORTS == frozenset({5432, 5433, 6432, 6543})
        assert mod.ALLOWED_SSL_MODES == frozenset({"require", "verify-ca", "verify-full"})
        assert mod.DEFAULT_SSL_MODE == "require"
        assert mod.DEFAULT_STATEMENT_TIMEOUT_MS == 15_000
        assert mod.MIN_STATEMENT_TIMEOUT_MS == 1_000
        assert mod.MAX_STATEMENT_TIMEOUT_MS == 30_000
        assert mod.DEFAULT_MAX_ROWS == 50_000
        assert mod.MAX_ALLOWED_ROWS == 100_000
        assert mod.DEFAULT_PREVIEW_ROWS == 50
        assert mod.MAX_COLUMNS == 200
        assert isinstance(mod.FORBIDDEN_CONFIG_KEYS, (frozenset, set, list, tuple))
        for key in (
            "query",
            "sql",
            "raw_sql",
            "password",
            "passwd",
            "pass",
            "username",
            "user",
            "dsn",
            "connection_string",
            "uri",
            "url",
        ):
            assert key in mod.FORBIDDEN_CONFIG_KEYS

    def test_postgres_validation_error_is_value_error_subclass(self) -> None:
        mod = _import_postgres_reader()
        assert issubclass(mod.PostgresValidationError, ValueError)

    def test_postgres_connector_error_is_runtime_error_with_is_transient_and_category(self) -> None:
        mod = _import_postgres_reader()
        assert issubclass(mod.PostgresConnectorError, RuntimeError)
        err = mod.PostgresConnectorError("falha transitória", is_transient=True, category="network")
        assert err.is_transient is True
        assert err.category == "network"
        err2 = mod.PostgresConnectorError("falha permanente", is_transient=False, category="auth")
        assert err2.is_transient is False
        assert err2.category == "auth"

    def test_postgres_source_config_type_exists(self) -> None:
        mod = _import_postgres_reader()
        assert hasattr(mod, "PostgresSourceConfig")

    def test_postgres_inspection_result_type_exists(self) -> None:
        mod = _import_postgres_reader()
        assert hasattr(mod, "PostgresInspectionResult")


# ---------------------------------------------------------------------------
# 3. app.engine.postgres_reader.parse_postgres_config
# ---------------------------------------------------------------------------


class TestParsePostgresConfig:
    def test_accepts_valid_config_with_defaults(self) -> None:
        mod = _import_postgres_reader()
        cfg = mod.parse_postgres_config(
            {
                "host": PUBLIC_HOST,
                "port": 5432,
                "database": "analytics",
                "schema": "public",
                "table": "orders",
            }
        )
        assert cfg.host == PUBLIC_HOST
        assert cfg.port == 5432
        assert cfg.database == "analytics"
        assert cfg.schema == "public"
        assert cfg.table == "orders"
        assert cfg.columns is None
        assert cfg.order_by is None
        assert cfg.order_direction == "asc"
        assert cfg.sslmode == "require"
        assert cfg.statement_timeout_ms == mod.DEFAULT_STATEMENT_TIMEOUT_MS
        assert cfg.max_rows == mod.DEFAULT_MAX_ROWS

    def test_accepts_optional_columns_order_by_sslmode_statement_timeout_max_rows(self) -> None:
        mod = _import_postgres_reader()
        cfg = mod.parse_postgres_config(
            {
                "host": PUBLIC_IP,
                "port": 6432,
                "database": "db",
                "schema": "public",
                "table": "orders",
                "columns": ("id", "amount"),
                "order_by": "created_at",
                "order_direction": "desc",
                "sslmode": "verify-full",
                "statement_timeout_ms": 5000,
                "max_rows": 1000,
            }
        )
        assert tuple(cfg.columns or ()) == ("id", "amount")
        assert cfg.order_by == "created_at"
        assert cfg.order_direction == "desc"
        assert cfg.sslmode == "verify-full"
        assert cfg.statement_timeout_ms == 5000
        assert cfg.max_rows == 1000

    @pytest.mark.parametrize("bad_sslmode", ["disable", "allow", "prefer", "invalid"])
    def test_rejects_invalid_sslmode(self, bad_sslmode: str) -> None:
        mod = _import_postgres_reader()
        with pytest.raises(mod.PostgresValidationError):
            mod.parse_postgres_config(
                {
                    "host": PUBLIC_HOST,
                    "database": "db",
                    "schema": "public",
                    "table": "t",
                    "sslmode": bad_sslmode,
                }
            )

    @pytest.mark.parametrize(
        "forbidden_key",
        [
            "query",
            "sql",
            "raw_sql",
            "password",
            "passwd",
            "pass",
            "username",
            "user",
            "dsn",
            "connection_string",
            "uri",
            "url",
        ],
    )
    def test_rejects_forbidden_config_keys(self, forbidden_key: str) -> None:
        mod = _import_postgres_reader()
        config = {
            "host": PUBLIC_HOST,
            "port": 5432,
            "database": "db",
            "schema": "public",
            "table": "t",
            forbidden_key: "value",
        }
        with pytest.raises(mod.PostgresValidationError):
            mod.parse_postgres_config(config)

    @pytest.mark.parametrize(
        "bad_ident", ["orders; DROP TABLE users--", "public.orders", "1bad", "a b", "drop table", "SELECT 1"]
    )
    def test_rejects_invalid_identifiers_in_schema_table_columns_order_by(self, bad_ident: str) -> None:
        mod = _import_postgres_reader()
        base = {"host": PUBLIC_HOST, "database": "db", "table": "orders"}
        for field in ("schema", "table", "order_by"):
            config = dict(base)
            config[field] = bad_ident
            with pytest.raises(mod.PostgresValidationError):
                mod.parse_postgres_config(config)

    def test_rejects_columns_empty_duplicated_over_max(self) -> None:
        mod = _import_postgres_reader()
        base = {"host": PUBLIC_HOST, "database": "db", "schema": "public", "table": "t"}
        with pytest.raises(mod.PostgresValidationError):
            mod.parse_postgres_config({**base, "columns": []})
        with pytest.raises(mod.PostgresValidationError):
            mod.parse_postgres_config({**base, "columns": ["id", "id"]})
        with pytest.raises(mod.PostgresValidationError):
            mod.parse_postgres_config({**base, "columns": [f"col{i}" for i in range(mod.MAX_COLUMNS + 1)]})

    @pytest.mark.parametrize("bad_schema", ["pg_catalog", "information_schema", "pg_toast", "pg_temp_1"])
    def test_rejects_system_schemas(self, bad_schema: str) -> None:
        mod = _import_postgres_reader()
        with pytest.raises(mod.PostgresValidationError):
            mod.parse_postgres_config(
                {"host": PUBLIC_HOST, "database": "db", "schema": bad_schema, "table": "t"}
            )

    @pytest.mark.parametrize(
        "bad_direction", ["ascending", "descending", "invalid", "asc; DROP", "", None, 1]
    )
    def test_rejects_invalid_order_direction(self, bad_direction: Any) -> None:
        mod = _import_postgres_reader()
        with pytest.raises(mod.PostgresValidationError):
            mod.parse_postgres_config(
                {
                    "host": PUBLIC_HOST,
                    "database": "db",
                    "schema": "public",
                    "table": "t",
                    "order_direction": bad_direction,
                }
            )

    def test_order_direction_desc_normalized(self) -> None:
        mod = _import_postgres_reader()
        cfg = mod.parse_postgres_config(
            {
                "host": PUBLIC_HOST,
                "database": "db",
                "schema": "public",
                "table": "t",
                "order_direction": "DESC",
            }
        )
        assert cfg.order_direction == "desc"

    @pytest.mark.parametrize("bad_timeout", [0, 999, 30001, True, False, -5])
    def test_rejects_statement_timeout_out_of_range_or_bool(self, bad_timeout: Any) -> None:
        mod = _import_postgres_reader()
        with pytest.raises(mod.PostgresValidationError):
            mod.parse_postgres_config(
                {
                    "host": PUBLIC_HOST,
                    "database": "db",
                    "schema": "public",
                    "table": "t",
                    "statement_timeout_ms": bad_timeout,
                }
            )

    @pytest.mark.parametrize("bad_max_rows", [0, 100001, True, False, -1])
    def test_rejects_max_rows_out_of_range_or_bool(self, bad_max_rows: Any) -> None:
        mod = _import_postgres_reader()
        with pytest.raises(mod.PostgresValidationError):
            mod.parse_postgres_config(
                {
                    "host": PUBLIC_HOST,
                    "database": "db",
                    "schema": "public",
                    "table": "t",
                    "max_rows": bad_max_rows,
                }
            )

    @pytest.mark.parametrize("bad_database", ["", "   ", "a b", "drop;", "db\nname", "db\x00name", "a" * 64])
    def test_rejects_invalid_database(self, bad_database: str) -> None:
        mod = _import_postgres_reader()
        with pytest.raises(mod.PostgresValidationError):
            mod.parse_postgres_config(
                {"host": PUBLIC_HOST, "database": bad_database, "schema": "public", "table": "t"}
            )


# ---------------------------------------------------------------------------
# 4. app.engine.postgres_reader.extract_postgres_credentials
# ---------------------------------------------------------------------------


class TestExtractPostgresCredentials:
    def test_accepts_non_empty_username_password_without_control_chars(self) -> None:
        mod = _import_postgres_reader()
        creds = mod.extract_postgres_credentials(
            {"username": "ro_reader", "password": "SuperSecretPgPassword!99"}
        )
        assert creds == {"username": "ro_reader", "password": "SuperSecretPgPassword!99"}

    @pytest.mark.parametrize(
        "creds", [{}, {"username": ""}, {"password": ""}, {"username": "u"}, {"password": "p"}]
    )
    def test_rejects_missing_or_empty_username_or_password(self, creds: dict[str, str]) -> None:
        mod = _import_postgres_reader()
        with pytest.raises(mod.PostgresValidationError):
            mod.extract_postgres_credentials(creds)

    @pytest.mark.parametrize("bad_value", ["\x00secret", "sec\rret", "sec\nret", "sec\tret"])
    def test_rejects_credentials_with_control_characters(self, bad_value: str) -> None:
        mod = _import_postgres_reader()
        with pytest.raises(mod.PostgresValidationError):
            mod.extract_postgres_credentials({"username": "u", "password": bad_value})


# ---------------------------------------------------------------------------
# 5. app.engine.postgres_reader.build_postgres_select_query
# ---------------------------------------------------------------------------


class TestBuildPostgresSelectQuery:
    def test_returns_composed_with_identifier_and_limit(self) -> None:
        mod = _import_postgres_reader()
        import psycopg.sql as sql

        cfg = mod.PostgresSourceConfig(  # type: ignore[attr-defined]
            host=PUBLIC_HOST,
            port=5432,
            database="db",
            schema="public",
            table="orders",
            columns=("id", "amount"),
            order_by="created_at",
            order_direction="asc",
            sslmode="require",
            statement_timeout_ms=15000,
            max_rows=5000,
        )
        query = mod.build_postgres_select_query(cfg, limit=100)
        assert isinstance(query, sql.Composed)
        rendered = query.as_string(None)
        assert "SELECT" in rendered.upper()
        assert "public" in rendered
        assert "orders" in rendered
        assert "id" in rendered and "amount" in rendered
        assert "ORDER BY" in rendered.upper()
        assert "ASC" in rendered.upper()
        assert "LIMIT 100" in rendered.upper()

    def test_uses_select_when_columns_none(self) -> None:
        mod = _import_postgres_reader()

        cfg = mod.PostgresSourceConfig(  # type: ignore[attr-defined]
            host=PUBLIC_HOST,
            port=5432,
            database="db",
            schema="public",
            table="orders",
            columns=None,
            order_by=None,
            order_direction="asc",
            sslmode="require",
            statement_timeout_ms=15000,
            max_rows=5000,
        )
        query = mod.build_postgres_select_query(cfg)
        rendered = query.as_string(None)
        assert "SELECT *" in rendered.upper()
        assert "ORDER BY" not in rendered.upper()
        assert "LIMIT 5000" in rendered.upper()

    def test_limit_capped_at_max_rows(self) -> None:
        mod = _import_postgres_reader()

        cfg = mod.PostgresSourceConfig(  # type: ignore[attr-defined]
            host=PUBLIC_HOST,
            port=5432,
            database="db",
            schema="public",
            table="orders",
            columns=None,
            order_by=None,
            order_direction="asc",
            sslmode="require",
            statement_timeout_ms=15000,
            max_rows=5000,
        )
        query = mod.build_postgres_select_query(cfg, limit=999999)
        rendered = query.as_string(None)
        assert "LIMIT 5000" in rendered.upper()

    def test_supports_desc(self) -> None:
        mod = _import_postgres_reader()

        cfg = mod.PostgresSourceConfig(  # type: ignore[attr-defined]
            host=PUBLIC_HOST,
            port=5432,
            database="db",
            schema="public",
            table="orders",
            columns=["id"],
            order_by="id",
            order_direction="desc",
            sslmode="require",
            statement_timeout_ms=15000,
            max_rows=5000,
        )
        query = mod.build_postgres_select_query(cfg)
        rendered = query.as_string(None)
        assert "DESC" in rendered.upper()


# ---------------------------------------------------------------------------
# 6. open_readonly_postgres_connection / inspect_postgres_source / iter_postgres_chunks
# ---------------------------------------------------------------------------


class TestReadOnlyConnectionAndInspection:
    def test_connect_calls_psycopg_connect_with_readonly_params(
        self, mock_dns: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mod = _import_postgres_reader()
        captured: dict[str, Any] = {}

        def _fake_connect(*args, **kwargs):
            captured.update(kwargs)
            conn = MagicMock()
            conn.autocommit = False
            return conn

        import psycopg as pg_mod

        monkeypatch.setattr(pg_mod, "connect", _fake_connect)
        credentials = {"username": "ro_reader", "password": "SuperSecretPgPassword!99"}
        cfg = mod.PostgresSourceConfig(  # type: ignore[attr-defined]
            host=PUBLIC_HOST,
            port=5432,
            database="analytics",
            schema="public",
            table="orders",
            columns=None,
            order_by=None,
            order_direction="asc",
            sslmode="require",
            statement_timeout_ms=15000,
            max_rows=5000,
        )
        with mod.open_readonly_postgres_connection(cfg, credentials) as (conn, target):  # type: ignore[attr-defined]
            assert conn is not None
        assert captured.get("host") == PUBLIC_HOST
        assert captured.get("hostaddr") == PUBLIC_IP
        assert captured.get("port") == 5432
        assert captured.get("dbname") == "analytics"
        assert captured.get("user") == "ro_reader"
        assert captured.get("password") == "SuperSecretPgPassword!99"
        assert captured.get("sslmode") == "require"
        assert captured.get("autocommit") is False
        assert captured.get("application_name") == "dataops-hub-ro"
        options = captured.get("options", "")
        assert "default_transaction_read_only=on" in options
        assert "statement_timeout=15000" in options

    def test_executes_set_transaction_read_only_before_queries(
        self, mock_dns: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mod = _import_postgres_reader()
        calls: list[str] = []

        def _fake_connect(*args, **kwargs):
            conn = MagicMock()
            cur = _make_mock_cursor()
            conn.cursor.return_value = cur

            def _execute(sql, *a, **k):
                calls.append(str(sql))

            cur.execute = _execute
            return conn

        import psycopg as pg_mod

        monkeypatch.setattr(pg_mod, "connect", _fake_connect)
        credentials = {"username": "ro_reader", "password": "p"}
        cfg = mod.PostgresSourceConfig(  # type: ignore[attr-defined]
            host=PUBLIC_HOST,
            port=5432,
            database="db",
            schema="public",
            table="t",
            columns=None,
            order_by=None,
            order_direction="asc",
            sslmode="require",
            statement_timeout_ms=15000,
            max_rows=5000,
        )
        with mod.open_readonly_postgres_connection(cfg, credentials) as (conn, target):  # type: ignore[attr-defined]
            mod.inspect_postgres_source(cfg, credentials, preview_rows=5)  # type: ignore[attr-defined]
        assert any("READ ONLY" in c.upper() for c in calls), (
            f"SET TRANSACTION READ ONLY não executado: {calls}"
        )

    def test_rollback_and_close_called_never_commit(
        self, mock_dns: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mod = _import_postgres_reader()
        events: list[str] = []

        def _fake_connect(*args, **kwargs):
            conn = MagicMock()
            cur = _make_mock_cursor()
            conn.cursor.return_value = cur

            def _rollback():
                events.append("rollback")

            def _close():
                events.append("close")

            def _commit():
                events.append("commit")

            conn.rollback = _rollback
            conn.close = _close
            conn.commit = _commit
            return conn

        import psycopg as pg_mod

        monkeypatch.setattr(pg_mod, "connect", _fake_connect)
        credentials = {"username": "ro_reader", "password": "p"}
        cfg = mod.PostgresSourceConfig(  # type: ignore[attr-defined]
            host=PUBLIC_HOST,
            port=5432,
            database="db",
            schema="public",
            table="t",
            columns=None,
            order_by=None,
            order_direction="asc",
            sslmode="require",
            statement_timeout_ms=15000,
            max_rows=5000,
        )
        with mod.open_readonly_postgres_connection(cfg, credentials) as (conn, target):  # type: ignore[attr-defined]
            mod.inspect_postgres_source(cfg, credentials, preview_rows=5)  # type: ignore[attr-defined]
        assert "rollback" in events
        assert "close" in events
        assert "commit" not in events

    def test_blocks_self_connection_same_host_and_port(
        self, mock_dns: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mod = _import_postgres_reader()
        import psycopg as pg_mod

        from app.core.ssrf import SSRFBlockedError

        monkeypatch.setenv("DATABASE_URL", f"postgresql+psycopg://u:p@{PUBLIC_HOST}:5432/dataops_hub")
        _clear_settings_cache()

        connect_called = False

        def _fake_connect(*args, **kwargs):
            nonlocal connect_called
            connect_called = True
            return MagicMock()

        monkeypatch.setattr(pg_mod, "connect", _fake_connect)
        credentials = {"username": "u", "password": "p"}
        cfg = mod.PostgresSourceConfig(  # type: ignore[attr-defined]
            host=PUBLIC_HOST,
            port=5432,
            database="dataops_hub",
            schema="public",
            table="t",
            columns=None,
            order_by=None,
            order_direction="asc",
            sslmode="require",
            statement_timeout_ms=15000,
            max_rows=5000,
        )
        with pytest.raises(SSRFBlockedError):
            with mod.open_readonly_postgres_connection(cfg, credentials):  # type: ignore[attr-defined]
                pass
        assert connect_called is False

    def test_blocks_self_connection_same_resolved_ip_and_port(
        self, mock_dns: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mod = _import_postgres_reader()
        import psycopg as pg_mod

        from app.core.ssrf import SSRFBlockedError

        monkeypatch.setenv("DATABASE_URL", f"postgresql+psycopg://u:p@{PUBLIC_HOST}:5432/dataops_hub")
        _clear_settings_cache()

        connect_called = False

        def _fake_connect(*args, **kwargs):
            nonlocal connect_called
            connect_called = True
            return MagicMock()

        monkeypatch.setattr(pg_mod, "connect", _fake_connect)
        credentials = {"username": "u", "password": "p"}
        cfg = mod.PostgresSourceConfig(  # type: ignore[attr-defined]
            host=PUBLIC_IP,
            port=5432,
            database="dataops_hub",
            schema="public",
            table="t",
            columns=None,
            order_by=None,
            order_direction="asc",
            sslmode="require",
            statement_timeout_ms=15000,
            max_rows=5000,
        )
        with pytest.raises(SSRFBlockedError):
            with mod.open_readonly_postgres_connection(cfg, credentials):  # type: ignore[attr-defined]
                pass
        assert connect_called is False

    def test_iter_postgres_chunks_uses_named_server_side_cursor_fetchmany(
        self, mock_dns: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mod = _import_postgres_reader()
        cursor_calls: list[dict[str, Any]] = []

        def _fake_connect(*args, **kwargs):
            conn = MagicMock()

            def _cursor(name=None, **k):
                cursor_calls.append({"name": name})
                return _make_mock_cursor(
                    description=[ColumnDesc("id"), ColumnDesc("amount")],
                    fetchmany_side_effect=[
                        [(1, 10.0), (2, 20.0)],
                        [(3, 30.0)],
                        [],
                    ],
                )

            conn.cursor = _cursor
            return conn

        import psycopg as pg_mod

        monkeypatch.setattr(pg_mod, "connect", _fake_connect)
        credentials = {"username": "u", "password": "p"}
        cfg = mod.PostgresSourceConfig(  # type: ignore[attr-defined]
            host=PUBLIC_HOST,
            port=5432,
            database="db",
            schema="public",
            table="t",
            columns=None,
            order_by=None,
            order_direction="asc",
            sslmode="require",
            statement_timeout_ms=15000,
            max_rows=5000,
        )
        chunks = list(mod.iter_postgres_chunks(cfg, credentials, chunksize=2))  # type: ignore[attr-defined]
        assert len(chunks) == 2
        assert any(c["name"] for c in cursor_calls), "server-side named cursor obrigatório"
        for chunk in chunks:
            assert chunk.index.name == "row_number"
        row_numbers = [int(i) for chunk in chunks for i in chunk.index]
        assert row_numbers == [1, 2, 3], f"row_number deve ser 1-based contíguo entre chunks: {row_numbers}"

    def test_iter_postgres_chunks_respects_max_rows_ceiling(
        self, mock_dns: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mod = _import_postgres_reader()

        def _fake_connect(*args, **kwargs):
            conn = MagicMock()

            def _cursor(name=None, **k):
                return _make_mock_cursor(
                    description=[ColumnDesc("id"), ColumnDesc("amount")],
                    fetchmany_side_effect=[[(i, float(i)) for i in range(1, 11)], []],
                )

            conn.cursor = _cursor
            return conn

        import psycopg as pg_mod

        monkeypatch.setattr(pg_mod, "connect", _fake_connect)
        credentials = {"username": "u", "password": "p"}
        cfg = mod.PostgresSourceConfig(  # type: ignore[attr-defined]
            host=PUBLIC_HOST,
            port=5432,
            database="db",
            schema="public",
            table="t",
            columns=None,
            order_by=None,
            order_direction="asc",
            sslmode="require",
            statement_timeout_ms=15000,
            max_rows=5,
        )
        chunks = list(mod.iter_postgres_chunks(cfg, credentials, chunksize=10))  # type: ignore[attr-defined]
        total_rows = sum(len(c) for c in chunks)
        assert total_rows == 5

    def test_inspect_postgres_source_returns_result_respecting_preview_rows(
        self, mock_dns: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mod = _import_postgres_reader()
        sample_rows = [(1, "a", 10.0), (2, "b", 20.0)]

        def _fake_connect(*args, **kwargs):
            conn = MagicMock()
            cur = _make_mock_cursor(
                description=[ColumnDesc("id"), ColumnDesc("name"), ColumnDesc("amount")],
                fetchmany_side_effect=[sample_rows],
            )
            conn.cursor.return_value = cur
            return conn

        import psycopg as pg_mod

        monkeypatch.setattr(pg_mod, "connect", _fake_connect)
        credentials = {"username": "u", "password": "p"}
        cfg = mod.PostgresSourceConfig(  # type: ignore[attr-defined]
            host=PUBLIC_HOST,
            port=5432,
            database="db",
            schema="public",
            table="t",
            columns=None,
            order_by=None,
            order_direction="asc",
            sslmode="require",
            statement_timeout_ms=15000,
            max_rows=5000,
        )
        result = mod.inspect_postgres_source(cfg, credentials, preview_rows=2)  # type: ignore[attr-defined]
        assert isinstance(result, mod.PostgresInspectionResult)  # type: ignore[attr-defined]
        assert result.columns == ["id", "name", "amount"]
        assert result.schema == "public"
        assert result.table == "t"
        assert result.resolved_ip == PUBLIC_IP
        assert result.sample_row_count == 2


# ---------------------------------------------------------------------------
# 7. Higiene de erros psycopg -> PostgresConnectorError (sem vazar senha/usuario)
# ---------------------------------------------------------------------------


class TestErrorHygiene:
    @pytest.mark.parametrize(
        "exc_cls, transient",
        [
            ("OperationalError", True),
            ("QueryCanceled", True),
            ("InvalidPassword", False),
            ("InsufficientPrivilege", False),
            ("UndefinedTable", False),
            ("ReadOnlySqlTransaction", False),
        ],
    )
    def test_psycopg_errors_converted_to_postgres_connector_error(
        self, exc_cls: str, transient: bool, mock_dns: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mod = _import_postgres_reader()
        pg_err = getattr(pg_errors, exc_cls)  # type: ignore[attr-defined]

        def _fake_connect(*args, **kwargs):
            conn = MagicMock()
            cur = _make_mock_cursor(execute_side_effect=pg_err("sensitive detail password=secret user=admin"))
            conn.cursor.return_value = cur
            return conn

        import psycopg as pg_mod

        monkeypatch.setattr(pg_mod, "connect", _fake_connect)
        credentials = {"username": "admin", "password": "secret"}
        cfg = mod.PostgresSourceConfig(  # type: ignore[attr-defined]
            host=PUBLIC_HOST,
            port=5432,
            database="db",
            schema="public",
            table="t",
            columns=None,
            order_by=None,
            order_direction="asc",
            sslmode="require",
            statement_timeout_ms=15000,
            max_rows=5000,
        )
        with pytest.raises(mod.PostgresConnectorError) as exc_info:
            mod.inspect_postgres_source(cfg, credentials, preview_rows=5)  # type: ignore[attr-defined]
        err = exc_info.value
        assert err.is_transient is transient
        text = str(err)
        assert "secret" not in text
        assert "admin" not in text
        assert "password=secret" not in text


# ---------------------------------------------------------------------------
# 8. Despacho em app.engine.connectors.extract_source_chunks para source_type="postgres"
# ---------------------------------------------------------------------------


class TestConnectorsDispatchPostgres:
    def test_extract_source_chunks_dispatches_for_postgres(
        self, db_session: Any, mock_dns: dict[str, list[str]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import uuid

        import pandas as pd

        from app.core.encryption import encrypt_credentials
        from app.db.models import DataSource
        from app.engine.connectors import extract_source_chunks

        source_id = uuid.uuid4()
        encrypted_blob, _ = encrypt_credentials(
            {"username": "ro_reader", "password": "SuperSecretPgPassword!99"}, source_id
        )
        source = DataSource(
            id=source_id,
            slug="pg-source",
            name="Postgres Source",
            source_type="postgres",
            config_json={
                "host": PUBLIC_HOST,
                "port": 5432,
                "database": "db",
                "schema": "public",
                "table": "orders",
            },
            credentials_encrypted=encrypted_blob,
            credentials_key_version=1,
            credential_keys_json=["username", "password"],
            is_demo_seed=False,
            is_active=True,
        )
        db_session.add(source)
        db_session.commit()
        db_session.refresh(source)

        def _fake_connect(*args, **kwargs):
            conn = MagicMock()
            conn.autocommit = False

            def _cursor(name=None, **k):
                return _make_mock_cursor(
                    description=[ColumnDesc("id"), ColumnDesc("amount")],
                    fetchmany_side_effect=[
                        [(1, 10.0), (2, 20.0)],
                        [],
                    ],
                )

            conn.cursor = _cursor
            return conn

        import psycopg as pg_mod

        monkeypatch.setattr(pg_mod, "connect", _fake_connect)
        chunks = list(extract_source_chunks(db_session, source, chunksize=2))

        assert len(chunks) == 1
        assert list(chunks[0].index) == [1, 2]
        assert chunks[0].index.name == "row_number"
        assert list(chunks[0].columns) == ["id", "amount"]
        assert isinstance(chunks[0], pd.DataFrame)


# ---------------------------------------------------------------------------
# 9. app.worker.executor: _is_permanent_error e sanitize_execution_error
# ---------------------------------------------------------------------------


class TestExecutorClassificationAndSanitization:
    def _import_executor(self) -> Any:
        return importlib.import_module("app.worker.executor")

    def test_is_permanent_error_transient_for_postgres_connector_error_is_transient_true(self) -> None:
        mod = self._import_executor()
        from app.engine.postgres_reader import PostgresConnectorError

        exc = PostgresConnectorError("rede instável", is_transient=True, category="network")
        assert mod._is_permanent_error(exc) is False

    def test_is_permanent_error_permanent_for_postgres_connector_error_is_transient_false(self) -> None:
        mod = self._import_executor()
        from app.engine.postgres_reader import PostgresConnectorError

        exc = PostgresConnectorError("senha inválida", is_transient=False, category="auth")
        assert mod._is_permanent_error(exc) is True

    def test_sanitize_execution_error_postgres_connector_error_no_secrets(self) -> None:
        mod = self._import_executor()
        from app.engine.postgres_reader import PostgresConnectorError

        exc = PostgresConnectorError(
            "password=secret user=admin detalhe cru", is_transient=False, category="auth"
        )
        error_type, safe_summary = mod.sanitize_execution_error(exc, stage="extract")
        assert "secret" not in safe_summary
        assert "admin" not in safe_summary
        assert "password=" not in safe_summary
        assert error_type == "PostgresConnectorError"

    def test_sanitize_execution_error_ssrf_blocked_safe_summary(self) -> None:
        mod = self._import_executor()
        from app.core.ssrf import SSRFBlockedError

        exc = SSRFBlockedError("blocked 169.254.169.254")
        error_type, safe_summary = mod.sanitize_execution_error(exc, stage="extract")
        assert error_type == "SSRFBlockedError"
        assert "anti-SSRF" in safe_summary or "bloqueada" in safe_summary or "bloqueado" in safe_summary


# ---------------------------------------------------------------------------
# 10. Teste condicional PostgreSQL 16 real (skipif sem TEST_DATABASE_URL)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").startswith("postgres"),
    reason="Requires PostgreSQL TEST_DATABASE_URL",
)
class TestPostgres16ReadOnlyReal:
    def test_readonly_connection_rejects_write_with_readonly_sql_transaction(self) -> None:
        import psycopg

        dsn = os.environ["TEST_DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://", 1)
        conn = psycopg.connect(dsn, autocommit=False, options="-c default_transaction_read_only=on")
        try:
            cur = conn.cursor()
            cur.execute("SET TRANSACTION READ ONLY")
            with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
                cur.execute("CREATE TABLE t (id int)")
            conn.rollback()
        finally:
            conn.close()
