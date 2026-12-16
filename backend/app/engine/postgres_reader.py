"""Read-only external PostgreSQL connector with anti-SSRF, query builder, and server-side chunking."""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import pandas as pd
import psycopg
from psycopg import errors as pg_errors
from psycopg import sql
from sqlalchemy.engine.url import make_url

from app.core.config import get_settings
from app.core.ssrf import SSRFBlockedError, ValidatedTcpTarget, validate_tcp_target

logger = logging.getLogger(__name__)

DEFAULT_POSTGRES_PORT = 5432
ALLOWED_POSTGRES_PORTS = frozenset({5432, 5433, 6432, 6543})
ALLOWED_SSL_MODES = frozenset({"require", "verify-ca", "verify-full"})
DEFAULT_SSL_MODE = "require"
DEFAULT_CONNECT_TIMEOUT_SECONDS = 5
DEFAULT_STATEMENT_TIMEOUT_MS = 15_000
MIN_STATEMENT_TIMEOUT_MS = 1_000
MAX_STATEMENT_TIMEOUT_MS = 30_000
DEFAULT_MAX_ROWS = 50_000
MAX_ALLOWED_ROWS = 100_000
DEFAULT_PREVIEW_ROWS = 50
MAX_COLUMNS = 200
FORBIDDEN_CONFIG_KEYS = frozenset(
    {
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
    }
)

_DATABASE_NAME_RE = re.compile(r"\A[A-Za-z0-9_.\-]{1,63}\Z")
_IDENTIFIER_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]{0,62}\Z")
_BLOCKED_SCHEMAS = frozenset({"pg_catalog", "information_schema"})
_ALLOWED_ORDER_DIRECTIONS = frozenset({"asc", "desc"})


class PostgresValidationError(ValueError):
    """Raised when declarative PostgreSQL config or credentials fail strict validation."""


class PostgresConnectorError(RuntimeError):
    """Sanitized runtime error from external PostgreSQL connection, auth, schema, or query."""

    def __init__(self, message: str, *, is_transient: bool = False, category: str = "query") -> None:
        super().__init__(message)
        self.is_transient = is_transient
        self.category = category


@dataclass(frozen=True, slots=True)
class PostgresSourceConfig:
    """Validated declarative configuration for a read-only external PostgreSQL source."""

    host: str
    port: int
    database: str
    schema: str
    table: str
    columns: tuple[str, ...] | None = None
    order_by: str | None = None
    order_direction: str = "asc"
    sslmode: str = DEFAULT_SSL_MODE
    statement_timeout_ms: int = DEFAULT_STATEMENT_TIMEOUT_MS
    max_rows: int = DEFAULT_MAX_ROWS


@dataclass(frozen=True, slots=True)
class PostgresInspectionResult:
    """Sanitized schema and sample row summary from a PostgreSQL read-only test."""

    columns: list[str]
    dtypes: dict[str, str]
    sample_row_count: int
    schema: str
    table: str
    resolved_ip: str


def _validate_identifier(raw: Any, field_name: str) -> str:
    if not isinstance(raw, str):
        raise PostgresValidationError(f"Campo '{field_name}' deve ser um identificador SQL válido.")
    cleaned = raw.strip()
    if not _IDENTIFIER_RE.fullmatch(cleaned):
        raise PostgresValidationError(
            f"Campo '{field_name}' contém identificador inválido (esperado ^[A-Za-z_][A-Za-z0-9_]{{0,62}}$)."
        )
    return cleaned


def _validate_int_range(raw: Any, field_name: str, *, min_val: int, max_val: int) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise PostgresValidationError(f"Campo '{field_name}' deve ser um inteiro.")
    if not (min_val <= raw <= max_val):
        raise PostgresValidationError(f"Campo '{field_name}' deve estar entre {min_val} e {max_val}.")
    return int(raw)


def parse_postgres_config(config: Mapping[str, Any]) -> PostgresSourceConfig:
    """Validate and normalize declarative PostgreSQL source configuration without network I/O."""
    if not isinstance(config, Mapping):
        raise PostgresValidationError("Configuração PostgreSQL deve ser um objeto JSON.")

    for key in config:
        if str(key).strip().lower() in FORBIDDEN_CONFIG_KEYS:
            raise PostgresValidationError(
                f"Chave de configuração '{key}' não é permitida em fontes PostgreSQL."
            )

    raw_host = config.get("host")
    if not isinstance(raw_host, str) or not raw_host.strip() or len(raw_host.strip()) > 255:
        raise PostgresValidationError("Campo 'host' deve ser uma string não vazia de até 255 caracteres.")
    host = raw_host.strip()

    if "port" in config:
        raw_port = config["port"]
        if isinstance(raw_port, bool) or not isinstance(raw_port, int):
            raise PostgresValidationError("Campo 'port' deve ser um número inteiro.")
        if raw_port not in ALLOWED_POSTGRES_PORTS:
            raise PostgresValidationError(
                f"Porta PostgreSQL {raw_port} não permitida (permitidas: {sorted(ALLOWED_POSTGRES_PORTS)})."
            )
        port = raw_port
    else:
        port = DEFAULT_POSTGRES_PORT

    raw_database = config.get("database")
    if not isinstance(raw_database, str) or not _DATABASE_NAME_RE.fullmatch(raw_database):
        raise PostgresValidationError(
            "Campo 'database' deve conter apenas letras, números, '_', '.' ou '-' (1 a 63 caracteres)."
        )
    database = raw_database

    if "schema" in config:
        schema = _validate_identifier(config["schema"], "schema")
    else:
        schema = "public"

    schema_lower = schema.lower()
    if schema_lower in _BLOCKED_SCHEMAS or schema_lower.startswith("pg_"):
        raise PostgresValidationError(f"Schema de sistema '{schema}' não é permitido.")

    table = _validate_identifier(config.get("table"), "table")
    table_lower = table.lower()
    if table_lower in _BLOCKED_SCHEMAS or table_lower.startswith("pg_"):
        raise PostgresValidationError(f"Tabela de sistema '{table}' não é permitida.")

    columns: tuple[str, ...] | None = None
    if "columns" in config and config["columns"] is not None:
        raw_columns = config["columns"]
        if not isinstance(raw_columns, (list, tuple)):
            raise PostgresValidationError("Campo 'columns' deve ser uma lista de identificadores.")
        if len(raw_columns) == 0:
            raise PostgresValidationError("Campo 'columns' não pode ser uma lista vazia.")
        if len(raw_columns) > MAX_COLUMNS:
            raise PostgresValidationError(f"Campo 'columns' excede o limite de {MAX_COLUMNS} colunas.")
        normalized_cols: list[str] = []
        seen_cols: set[str] = set()
        for col in raw_columns:
            col_name = _validate_identifier(col, "columns")
            if col_name in seen_cols:
                raise PostgresValidationError(f"Coluna duplicada em 'columns': '{col_name}'.")
            seen_cols.add(col_name)
            normalized_cols.append(col_name)
        columns = tuple(normalized_cols)

    order_by: str | None = None
    if "order_by" in config and config["order_by"] is not None:
        order_by = _validate_identifier(config["order_by"], "order_by")

    if "order_direction" in config:
        raw_direction = config["order_direction"]
        if not isinstance(raw_direction, str):
            raise PostgresValidationError("Campo 'order_direction' deve ser 'asc' ou 'desc'.")
        order_direction = raw_direction.strip().lower()
        if order_direction not in _ALLOWED_ORDER_DIRECTIONS:
            raise PostgresValidationError("Campo 'order_direction' deve ser 'asc' ou 'desc'.")
    else:
        order_direction = "asc"

    if "sslmode" in config:
        raw_sslmode = config["sslmode"]
        if not isinstance(raw_sslmode, str):
            raise PostgresValidationError("Campo 'sslmode' deve ser uma string válida.")
        sslmode = raw_sslmode.strip().lower()
        if sslmode not in ALLOWED_SSL_MODES:
            raise PostgresValidationError(
                f"Modo SSL '{sslmode}' não permitido (permitidos: {sorted(ALLOWED_SSL_MODES)})."
            )
    else:
        sslmode = DEFAULT_SSL_MODE

    if "statement_timeout_ms" in config:
        statement_timeout_ms = _validate_int_range(
            config["statement_timeout_ms"],
            "statement_timeout_ms",
            min_val=MIN_STATEMENT_TIMEOUT_MS,
            max_val=MAX_STATEMENT_TIMEOUT_MS,
        )
    else:
        statement_timeout_ms = DEFAULT_STATEMENT_TIMEOUT_MS

    if "max_rows" in config:
        max_rows = _validate_int_range(
            config["max_rows"],
            "max_rows",
            min_val=1,
            max_val=MAX_ALLOWED_ROWS,
        )
    else:
        max_rows = DEFAULT_MAX_ROWS

    return PostgresSourceConfig(
        host=host,
        port=port,
        database=database,
        schema=schema,
        table=table,
        columns=columns,
        order_by=order_by,
        order_direction=order_direction,
        sslmode=sslmode,
        statement_timeout_ms=statement_timeout_ms,
        max_rows=max_rows,
    )


def _coerce_config(cfg_or_dict: PostgresSourceConfig | Mapping[str, Any]) -> PostgresSourceConfig:
    if isinstance(cfg_or_dict, PostgresSourceConfig):
        return parse_postgres_config(
            {
                "host": cfg_or_dict.host,
                "port": cfg_or_dict.port,
                "database": cfg_or_dict.database,
                "schema": cfg_or_dict.schema,
                "table": cfg_or_dict.table,
                "columns": cfg_or_dict.columns,
                "order_by": cfg_or_dict.order_by,
                "order_direction": cfg_or_dict.order_direction,
                "sslmode": cfg_or_dict.sslmode,
                "statement_timeout_ms": cfg_or_dict.statement_timeout_ms,
                "max_rows": cfg_or_dict.max_rows,
            }
        )
    return parse_postgres_config(cfg_or_dict)


def extract_postgres_credentials(credentials: Mapping[str, Any] | None) -> dict[str, str]:
    """Validate and extract username/password credentials without control characters."""
    if not isinstance(credentials, Mapping):
        raise PostgresValidationError("Credenciais PostgreSQL (username e password) são obrigatórias.")

    raw_user = credentials.get("username")
    raw_password = credentials.get("password")

    if not isinstance(raw_user, str) or not isinstance(raw_password, str):
        raise PostgresValidationError("Credenciais PostgreSQL devem conter 'username' e 'password' em texto.")

    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_user):
        raise PostgresValidationError("Campo 'username' contém caracteres de controle inválidos.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_password):
        raise PostgresValidationError("Campo 'password' contém caracteres de controle inválidos.")

    username = raw_user.strip()
    if not (1 <= len(username) <= 128):
        raise PostgresValidationError("Campo 'username' deve ter entre 1 e 128 caracteres.")
    if not (1 <= len(raw_password) <= 512):
        raise PostgresValidationError("Campo 'password' deve ter entre 1 e 512 caracteres.")

    return {"username": username, "password": raw_password}


def assert_not_internal_database(target: ValidatedTcpTarget) -> None:
    """Block attempts to connect an external PostgreSQL source back to the app's own DATABASE_URL."""
    database_url = get_settings().database_url
    try:
        parsed = make_url(database_url)
    except Exception:
        return

    if not (parsed.drivername or "").lower().startswith("postgres") or not parsed.host:
        return

    internal_host = parsed.host.strip().lower().rstrip(".")
    if internal_host.startswith("[") and internal_host.endswith("]"):
        internal_host = internal_host[1:-1]
    internal_port = int(parsed.port) if parsed.port is not None else DEFAULT_POSTGRES_PORT

    if target.port != internal_port:
        return

    if target.hostname == internal_host:
        raise SSRFBlockedError("Conexão ao banco de dados interno da aplicação não é permitida.")

    internal_ips: set[str] = set()
    try:
        ip_obj = ipaddress.ip_address(internal_host)
    except ValueError:
        try:
            addrinfos = socket.getaddrinfo(internal_host, internal_port, type=socket.SOCK_STREAM)
        except OSError:
            addrinfos = []
        for info in addrinfos:
            sockaddr = info[4]
            if not sockaddr:
                continue
            raw_ip = str(sockaddr[0]).split("%", 1)[0]
            try:
                internal_ips.add(str(ipaddress.ip_address(raw_ip)))
            except ValueError:
                continue
    else:
        internal_ips.add(str(ip_obj))

    if internal_ips and any(ip in internal_ips for ip in target.resolved_ips):
        raise SSRFBlockedError("Conexão ao IP do banco de dados interno da aplicação não é permitida.")


def build_postgres_select_query(
    cfg: PostgresSourceConfig,
    *,
    limit: int | None = None,
) -> sql.Composed:
    """Build a strictly parameterized read-only SELECT query with Identifier quoting and LIMIT."""
    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise PostgresValidationError("Parâmetro 'limit' deve ser um inteiro maior ou igual a 1.")
        effective_limit = min(limit, cfg.max_rows)
    else:
        effective_limit = cfg.max_rows

    if cfg.columns is None:
        columns_clause: sql.Composable = sql.SQL("*")
    else:
        columns_clause = sql.SQL(", ").join(sql.Identifier(col) for col in cfg.columns)

    parts: list[sql.Composable] = [
        sql.SQL("SELECT "),
        columns_clause,
        sql.SQL(" FROM "),
        sql.Identifier(cfg.schema, cfg.table),
    ]

    if cfg.order_by is not None:
        direction_sql = sql.SQL("DESC") if cfg.order_direction.strip().lower() == "desc" else sql.SQL("ASC")
        parts.extend(
            [
                sql.SQL(" ORDER BY "),
                sql.Identifier(cfg.order_by),
                sql.SQL(" "),
                direction_sql,
            ]
        )

    parts.extend([sql.SQL(" LIMIT "), sql.Literal(effective_limit)])
    return sql.Composed(parts)


def _map_psycopg_error(exc: psycopg.Error) -> PostgresConnectorError:
    """Convert raw psycopg exceptions into sanitized PostgresConnectorError without leaking secrets."""
    logger.warning(
        "PostgreSQL connector error",
        extra={
            "error_type": type(exc).__name__,
            "sqlstate": getattr(exc, "sqlstate", None),
        },
    )

    if isinstance(exc, pg_errors.QueryCanceled):
        return PostgresConnectorError(
            "Tempo limite da consulta PostgreSQL excedido.",
            is_transient=True,
            category="timeout",
        )
    if isinstance(
        exc,
        (
            pg_errors.InvalidPassword,
            pg_errors.InsufficientPrivilege,
            pg_errors.InvalidAuthorizationSpecification,
        ),
    ):
        return PostgresConnectorError(
            "Falha de autenticação ou permissão insuficiente no PostgreSQL externo.",
            is_transient=False,
            category="auth",
        )
    if isinstance(
        exc,
        (
            pg_errors.UndefinedTable,
            pg_errors.UndefinedColumn,
            pg_errors.InvalidSchemaName,
            pg_errors.InvalidCatalogName,
        ),
    ):
        return PostgresConnectorError(
            "Database, schema, tabela ou coluna não encontrada no PostgreSQL externo.",
            is_transient=False,
            category="schema",
        )
    if isinstance(exc, pg_errors.ReadOnlySqlTransaction):
        return PostgresConnectorError(
            "Operação de escrita bloqueada em transação somente leitura do PostgreSQL.",
            is_transient=False,
            category="read_only",
        )
    if isinstance(exc, psycopg.OperationalError):
        return PostgresConnectorError(
            "Falha transitória de conexão ou rede com o PostgreSQL externo.",
            is_transient=True,
            category="connection",
        )
    return PostgresConnectorError(
        "Erro ao consultar o PostgreSQL externo.",
        is_transient=False,
        category="query",
    )


@contextmanager
def open_readonly_postgres_connection(
    cfg_or_dict: PostgresSourceConfig | Mapping[str, Any],
    credentials: Mapping[str, Any] | None,
    *,
    connect_timeout: int = DEFAULT_CONNECT_TIMEOUT_SECONDS,
) -> Iterator[tuple[psycopg.Connection[Any], ValidatedTcpTarget]]:
    """Open an anti-SSRF pinned, TLS-enforced, read-only PostgreSQL connection."""
    cfg = _coerce_config(cfg_or_dict)
    creds = extract_postgres_credentials(credentials)
    conn: psycopg.Connection[Any] | None = None

    try:
        target = validate_tcp_target(
            cfg.host,
            cfg.port,
            allowed_ports=ALLOWED_POSTGRES_PORTS,
        )
        assert_not_internal_database(target)

        options = (
            f"-c default_transaction_read_only=on "
            f"-c statement_timeout={cfg.statement_timeout_ms} "
            f"-c lock_timeout=5000 "
            f"-c idle_in_transaction_session_timeout=30000"
        )
        conn = psycopg.connect(
            host=target.hostname,
            hostaddr=target.primary_ip,
            port=target.port,
            dbname=cfg.database,
            user=creds["username"],
            password=creds["password"],
            sslmode=cfg.sslmode,
            connect_timeout=connect_timeout,
            autocommit=False,
            application_name="dataops-hub-ro",
            options=options,
        )
        with conn.cursor() as setup_cur:
            setup_cur.execute("SET TRANSACTION READ ONLY")
        yield conn, target
    except psycopg.Error as exc:
        raise _map_psycopg_error(exc) from None
    finally:
        creds.clear()
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
            try:
                conn.close()
            except Exception:
                pass


def _extract_column_names(description: Any) -> list[str]:
    if not description:
        return []
    return [str(getattr(col, "name", col[0])) for col in description]


def inspect_postgres_source(
    cfg_or_dict: PostgresSourceConfig | Mapping[str, Any],
    credentials: Mapping[str, Any] | None,
    *,
    preview_rows: int = DEFAULT_PREVIEW_ROWS,
) -> PostgresInspectionResult:
    """Inspect schema, inferred dtypes, and bounded preview rows from a read-only PostgreSQL table."""
    if isinstance(preview_rows, bool) or not isinstance(preview_rows, int) or preview_rows < 1:
        raise PostgresValidationError("Parâmetro 'preview_rows' deve ser um inteiro maior ou igual a 1.")

    cfg = _coerce_config(cfg_or_dict)
    effective_preview = min(preview_rows, cfg.max_rows)
    query = build_postgres_select_query(cfg, limit=effective_preview)

    with open_readonly_postgres_connection(cfg, credentials) as (conn, target):
        with conn.cursor() as cur:
            cur.execute(query)
            columns = _extract_column_names(cur.description)
            raw_rows = list(cur.fetchmany(effective_preview))[:effective_preview]

    preview_df = pd.DataFrame(raw_rows, columns=columns) if columns else pd.DataFrame(raw_rows)
    dtypes = {str(col): str(dtype) for col, dtype in preview_df.dtypes.items()}
    return PostgresInspectionResult(
        columns=columns,
        dtypes=dtypes,
        sample_row_count=int(len(preview_df)),
        schema=cfg.schema,
        table=cfg.table,
        resolved_ip=target.primary_ip,
    )


def iter_postgres_chunks(
    cfg_or_dict: PostgresSourceConfig | Mapping[str, Any],
    credentials: Mapping[str, Any] | None,
    *,
    chunksize: int = 500,
) -> Iterator[pd.DataFrame]:
    """Stream read-only PostgreSQL rows via server-side named cursor preserving 1-based row_number."""
    if isinstance(chunksize, bool) or not isinstance(chunksize, int) or chunksize < 1:
        raise ValueError("chunksize must be >= 1.")

    cfg = _coerce_config(cfg_or_dict)
    query = build_postgres_select_query(cfg)

    def _iter() -> Iterator[pd.DataFrame]:
        cursor_name = f"dataops_ro_{uuid.uuid4().hex[:12]}"
        remaining = cfg.max_rows
        row_offset = 1

        with open_readonly_postgres_connection(cfg, credentials) as (conn, _target):
            with conn.cursor(name=cursor_name) as cur:
                cur.itersize = chunksize
                cur.execute(query)
                columns: list[str] | None = None
                while remaining > 0:
                    batch_limit = min(chunksize, remaining)
                    rows = list(cur.fetchmany(batch_limit))
                    if not rows:
                        break
                    rows = rows[:remaining]
                    if columns is None:
                        columns = _extract_column_names(cur.description)
                    chunk = pd.DataFrame(rows, columns=columns) if columns else pd.DataFrame(rows)
                    chunk.index = pd.RangeIndex(
                        start=row_offset,
                        stop=row_offset + len(chunk),
                        name="row_number",
                    )
                    row_offset += len(chunk)
                    remaining -= len(chunk)
                    yield chunk

    return _iter()
