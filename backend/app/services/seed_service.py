"""Deterministic, strictly idempotent demo seed service for DataOps Hub."""

from __future__ import annotations

import argparse
import hashlib
import logging
import re
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.security import hash_password
from app.db.models import (
    DataSource,
    Incident,
    Pipeline,
    PipelineRun,
    QualityReport,
    QuarantineRecord,
    RunLog,
    SourceCsvUpload,
    User,
)
from app.db.session import get_session_factory
from app.worker.scheduler import compute_next_run_at

logger = logging.getLogger(__name__)

_ANCHOR_TIME = datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)
_STRICT_ISO_ANCHOR_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$"
)


def _normalize_utc(value: datetime) -> datetime:
    """Normalize a naive or timezone-aware datetime to UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _timestamps_differ(current: datetime | None, target: datetime | None) -> bool:
    """Compare optional timestamps safely across SQLite (naive) and PostgreSQL (aware)."""
    if current is None and target is None:
        return False
    if current is None or target is None:
        return True
    return _normalize_utc(current) != _normalize_utc(target)


def resolve_seed_anchor_time(anchor_time: datetime | None = None) -> datetime:
    """Resolve the UTC anchor timestamp for demo seeding."""
    if anchor_time is not None:
        return _normalize_utc(anchor_time)

    raw_env_anchor = get_settings().seed_anchor_time
    if raw_env_anchor is not None and raw_env_anchor.strip():
        cleaned = raw_env_anchor.strip()
        if _STRICT_ISO_ANCHOR_RE.fullmatch(cleaned) is None:
            raise ValueError(
                "SEED_ANCHOR_TIME deve usar formato ISO-8601 completo com fuso horário "
                "(ex.: 2026-11-28T12:00:00Z)."
            )
        parsed = datetime.fromisoformat(cleaned)
        if parsed.tzinfo is None:
            raise ValueError("SEED_ANCHOR_TIME deve incluir fuso horário explícito.")
        return parsed.astimezone(UTC)

    return datetime.now(UTC).replace(minute=0, second=0, microsecond=0)


_FALLBACK_CSV_SAMPLES: dict[str, bytes] = {
    "orders_valid.csv": (
        b"order_id,customer_email,amount,currency,status,order_date\n"
        b"ORD-1001,ana.silva@example.com,249.90,BRL,paid,2026-11-01T10:15:00Z\n"
        b"ORD-1002,bruno.costa@example.com,89.50,BRL,paid,2026-11-02T14:22:00Z\n"
        b"ORD-1003,carla.mendes@example.com,1299.00,BRL,shipped,2026-11-03T09:05:00Z\n"
        b"ORD-1004,diego.alves@example.com,45.00,USD,paid,2026-11-04T18:40:00Z\n"
        b"ORD-1005,elena.rocha@example.com,520.75,BRL,delivered,2026-11-05T11:30:00Z\n"
        b"ORD-1006,felipe.lima@example.com,310.00,BRL,paid,2026-11-06T16:10:00Z\n"
        b"ORD-1007,gabriela.nunes@example.com,175.25,EUR,shipped,2026-11-07T08:50:00Z\n"
        b"ORD-1008,henrique.dias@example.com,640.00,BRL,delivered,2026-11-08T19:00:00Z\n"
        b"ORD-1009,isabela.martins@example.com,99.90,BRL,paid,2026-11-09T12:45:00Z\n"
        b"ORD-1010,joao.pereira@example.com,815.40,BRL,shipped,2026-11-10T15:20:00Z\n"
    ),
    "orders_with_errors.csv": (
        b"order_id,customer_email,amount,currency,status,order_date\n"
        b"ORD-2001,ana.silva@example.com,249.90,BRL,paid,2026-11-01T10:15:00Z\n"
        b"ORD-2002,invalid-email-format,89.50,BRL,paid,2026-11-02T14:22:00Z\n"
        b"ORD-2003,carla.mendes@example.com,-150.00,BRL,paid,2026-11-03T09:05:00Z\n"
        b"ORD-2004,diego.alves@example.com,45.00,XYZ,paid,2026-11-04T18:40:00Z\n"
        b"ORD-2005,,520.75,BRL,delivered,2026-11-05T11:30:00Z\n"
        b"ORD-2006,felipe.lima@example.com,not-a-number,BRL,paid,2026-11-06T16:10:00Z\n"
        b"ORD-2007,gabriela.nunes@example.com,175.25,BRL,unknown_status,2026-11-07T08:50:00Z\n"
        b"ORD-2008,henrique.dias@example.com,640.00,BRL,delivered,invalid-date\n"
        b"ORD-2001,duplicate.order@example.com,300.00,BRL,paid,2026-11-09T12:45:00Z\n"
        b"ORD-2010,joao.pereira@example.com,815.40,BRL,shipped,2026-11-10T15:20:00Z\n"
    ),
}


def _load_example_csv_bytes(filename: str) -> bytes:
    """Load sample CSV bytes from repository examples/ or container path with deterministic fallback."""
    candidates = (
        Path(__file__).resolve().parents[3] / "examples" / filename,
        Path("/examples") / filename,
        Path.cwd() / "examples" / filename,
    )
    for path in candidates:
        if path.is_file():
            return path.read_bytes()
    return _FALLBACK_CSV_SAMPLES[filename]


def _demo_sources_spec() -> list[dict[str, Any]]:
    return [
        {
            "slug": "orders-csv-source",
            "name": "E-commerce Orders CSV",
            "source_type": "csv",
            "description": "Ingestão diária de pedidos em CSV (referência: examples/orders_valid.csv).",
            "config_json": {
                "delimiter": ",",
                "encoding": "utf-8",
                "sample_file": "examples/orders_valid.csv",
            },
            "seed_csv_filename": "orders_valid.csv",
        },
        {
            "slug": "customers-rest-source",
            "name": "CRM Customers REST API",
            "source_type": "rest",
            "description": "Sincronização incremental de clientes via API REST autenticada.",
            "config_json": {
                "url": "https://api.example.com/v2/customers",
                "method": "GET",
                "pagination": "cursor",
                "timeout_seconds": 15,
            },
            "seed_csv_filename": None,
        },
        {
            "slug": "payments-ledger-source",
            "name": "Payments Ledger Export",
            "source_type": "csv",
            "description": (
                "Conciliação de transações financeiras e estornos (examples/orders_with_errors.csv)."
            ),
            "config_json": {
                "delimiter": ",",
                "encoding": "utf-8",
                "currency_whitelist": ["BRL", "USD", "EUR"],
                "sample_file": "examples/orders_with_errors.csv",
            },
            "seed_csv_filename": "orders_with_errors.csv",
        },
    ]


def _demo_pipelines_spec() -> list[dict[str, Any]]:
    return [
        {
            "slug": "orders-ingestion-daily",
            "name": "Orders Ingestion Daily",
            "description": (
                "Valida contrato de pedidos com Pandera e carrega registros normalizados no PostgreSQL."
            ),
            "source_slug": "orders-csv-source",
            "target_dataset": "orders_daily_clean",
            "schedule_type": "cron",
            "schedule_expr": "0 6 * * *",
            "schedule_cron": "0 6 * * *",
            "expected_schema_json": {
                "columns": {
                    "order_id": {"type": "str", "nullable": False},
                    "customer_email": {"type": "str", "nullable": False},
                    "amount": {"type": "float", "nullable": False},
                    "currency": {"type": "str", "nullable": False},
                    "status": {"type": "str", "nullable": False},
                    "order_date": {"type": "datetime", "nullable": False},
                }
            },
            "transform_rules_json": {
                "trim": ["order_id", "customer_email", "currency", "status"],
                "cast": {"amount": "float", "order_date": "datetime"},
                "record_key_fields": ["order_id"],
            },
            "quality_contract_json": {
                "engine": "pandera",
                "required_columns": [
                    "order_id",
                    "customer_email",
                    "amount",
                    "currency",
                    "status",
                    "order_date",
                ],
                "rules": ["amount > 0", "unique(order_id)", "valid_email(customer_email)"],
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
                "failure_policy": "quarantine_partial",
                "max_error_ratio": 1.0,
            },
            "transformation_config_json": {
                "deduplicate_by": "order_id",
                "normalize_currency": "uppercase",
            },
        },
        {
            "slug": "customers-crm-sync",
            "name": "CRM Customers Sync",
            "description": "Normaliza contatos de CRM, valida domínios de e-mail e atualiza base analítica.",
            "source_slug": "customers-rest-source",
            "target_dataset": "customers_crm_clean",
            "schedule_type": "cron",
            "schedule_expr": "*/30 * * * *",
            "schedule_cron": "*/30 * * * *",
            "expected_schema_json": {
                "columns": {
                    "customer_id": {"type": "str", "nullable": False},
                    "email": {"type": "str", "nullable": False},
                }
            },
            "transform_rules_json": {
                "trim": ["customer_id", "email"],
                "record_key_fields": ["customer_id"],
            },
            "quality_contract_json": {
                "engine": "pandera",
                "required_columns": ["customer_id", "email", "segment", "updated_at"],
                "rules": ["not_null(customer_id)", "valid_email(email)"],
            },
            "transformation_config_json": {
                "lowercase_fields": ["email"],
                "trim_strings": True,
            },
        },
        {
            "slug": "payments-reconciliation",
            "name": "Payments Reconciliation",
            "description": "Concilia liquidações e detecta discrepâncias monetárias e moedas não suportadas.",
            "source_slug": "payments-ledger-source",
            "target_dataset": "payments_reconciliation_clean",
            "schedule_type": "cron",
            "schedule_expr": "0 */4 * * *",
            "schedule_cron": "0 */4 * * *",
            "expected_schema_json": {
                "columns": {
                    "order_id": {"type": "str", "nullable": False, "required": True},
                    "customer_email": {"type": "str", "nullable": False, "required": True},
                    "amount": {"type": "float", "nullable": False, "required": True},
                    "currency": {"type": "str", "nullable": False, "required": True},
                    "status": {"type": "str", "nullable": False, "required": True},
                }
            },
            "transform_rules_json": {
                "trim": ["order_id", "currency", "status"],
                "record_key_fields": ["order_id"],
            },
            "quality_contract_json": {
                "engine": "pandera",
                "required_columns": ["order_id", "customer_email", "amount", "currency", "status"],
                "rules": ["amount > 0", "currency in ['BRL', 'USD', 'EUR']", "valid_email(customer_email)"],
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
                "failure_policy": "quarantine_partial",
                "max_error_ratio": 1.0,
            },
            "transformation_config_json": {
                "round_decimals": 2,
                "quarantine_on_schema_error": True,
            },
        },
    ]


def _demo_runs_spec() -> list[dict[str, Any]]:
    return [
        {
            "external_key": "demo-run-01",
            "pipeline_slug": "orders-ingestion-daily",
            "status": "SUCCESS",
            "days_ago": 14,
            "duration_ms": 1420,
            "rows_extracted": 500,
            "rows_processed": 500,
            "rows_quarantined": 0,
            "error_summary": None,
        },
        {
            "external_key": "demo-run-02",
            "pipeline_slug": "customers-crm-sync",
            "status": "SUCCESS",
            "days_ago": 13,
            "duration_ms": 980,
            "rows_extracted": 320,
            "rows_processed": 320,
            "rows_quarantined": 0,
            "error_summary": None,
        },
        {
            "external_key": "demo-run-03",
            "pipeline_slug": "payments-reconciliation",
            "status": "SUCCESS",
            "days_ago": 12,
            "duration_ms": 1850,
            "rows_extracted": 610,
            "rows_processed": 610,
            "rows_quarantined": 0,
            "error_summary": None,
        },
        {
            "external_key": "demo-run-04",
            "pipeline_slug": "orders-ingestion-daily",
            "status": "PARTIAL_SUCCESS",
            "days_ago": 11,
            "duration_ms": 1640,
            "rows_extracted": 520,
            "rows_processed": 512,
            "rows_quarantined": 8,
            "error_summary": "8 registros isolados em quarentena por e-mail inválido e valor negativo.",
        },
        {
            "external_key": "demo-run-05",
            "pipeline_slug": "customers-crm-sync",
            "status": "SUCCESS",
            "days_ago": 10,
            "duration_ms": 910,
            "rows_extracted": 340,
            "rows_processed": 340,
            "rows_quarantined": 0,
            "error_summary": None,
        },
        {
            "external_key": "demo-run-06",
            "pipeline_slug": "payments-reconciliation",
            "status": "FAILED",
            "days_ago": 9,
            "duration_ms": 430,
            "rows_extracted": 180,
            "rows_processed": 0,
            "rows_quarantined": 18,
            "error_summary": "Schema drift detectado: coluna obrigatória 'currency' ausente no lote.",
        },
        {
            "external_key": "demo-run-07",
            "pipeline_slug": "orders-ingestion-daily",
            "status": "SUCCESS",
            "days_ago": 8,
            "duration_ms": 1390,
            "rows_extracted": 540,
            "rows_processed": 540,
            "rows_quarantined": 0,
            "error_summary": None,
        },
        {
            "external_key": "demo-run-08",
            "pipeline_slug": "customers-crm-sync",
            "status": "SUCCESS",
            "days_ago": 7,
            "duration_ms": 1020,
            "rows_extracted": 355,
            "rows_processed": 355,
            "rows_quarantined": 0,
            "error_summary": None,
        },
        {
            "external_key": "demo-run-09",
            "pipeline_slug": "payments-reconciliation",
            "status": "SUCCESS",
            "days_ago": 6,
            "duration_ms": 1760,
            "rows_extracted": 640,
            "rows_processed": 640,
            "rows_quarantined": 0,
            "error_summary": None,
        },
        {
            "external_key": "demo-run-10",
            "pipeline_slug": "orders-ingestion-daily",
            "status": "PARTIAL_SUCCESS",
            "days_ago": 5,
            "duration_ms": 1590,
            "rows_extracted": 580,
            "rows_processed": 568,
            "rows_quarantined": 12,
            "error_summary": "12 registros enviados à quarentena por chaves duplicadas e moeda inválida.",
        },
        {
            "external_key": "demo-run-11",
            "pipeline_slug": "customers-crm-sync",
            "status": "SUCCESS",
            "days_ago": 4,
            "duration_ms": 940,
            "rows_extracted": 390,
            "rows_processed": 390,
            "rows_quarantined": 0,
            "error_summary": None,
        },
        {
            "external_key": "demo-run-12",
            "pipeline_slug": "payments-reconciliation",
            "status": "SUCCESS",
            "days_ago": 3,
            "duration_ms": 1910,
            "rows_extracted": 670,
            "rows_processed": 670,
            "rows_quarantined": 0,
            "error_summary": None,
        },
        {
            "external_key": "demo-run-13",
            "pipeline_slug": "orders-ingestion-daily",
            "status": "SUCCESS",
            "days_ago": 2,
            "duration_ms": 1480,
            "rows_extracted": 615,
            "rows_processed": 615,
            "rows_quarantined": 0,
            "error_summary": None,
        },
        {
            "external_key": "demo-run-14",
            "pipeline_slug": "customers-crm-sync",
            "status": "PARTIAL_SUCCESS",
            "days_ago": 1,
            "duration_ms": 1150,
            "rows_extracted": 410,
            "rows_processed": 403,
            "rows_quarantined": 7,
            "error_summary": "7 contatos rejeitados por e-mail nulo ou malformado.",
        },
        {
            "external_key": "demo-run-15",
            "pipeline_slug": "payments-reconciliation",
            "status": "FAILED",
            "days_ago": 0,
            "duration_ms": 520,
            "rows_extracted": 210,
            "rows_processed": 0,
            "rows_quarantined": 25,
            "error_summary": "Taxa de quarentena excedeu limite crítico de 10% durante conciliação.",
        },
    ]


def _demo_incidents_spec() -> list[dict[str, Any]]:
    return [
        {
            "external_key": "demo-inc-01",
            "pipeline_slug": "payments-reconciliation",
            "run_key": "demo-run-06",
            "category": "schema_drift",
            "title": "Schema drift no arquivo de conciliação de pagamentos",
            "description": "A coluna obrigatória 'currency' foi omitida no lote exportado pelo gateway.",
            "severity": "high",
            "status": "resolved",
            "root_cause": "Exportador legado removeu cabeçalho após atualização de template CSV.",
            "opened_days_ago": 9,
            "resolved_days_ago": 8,
        },
        {
            "external_key": "demo-inc-02",
            "pipeline_slug": "orders-ingestion-daily",
            "run_key": "demo-run-04",
            "category": "data_quality",
            "title": "Pico de registros de pedidos em quarentena (valores negativos)",
            "description": "Pedidos de estorno foram enviados no mesmo lote de vendas sem normalização.",
            "severity": "medium",
            "status": "resolved",
            "root_cause": "Filtro de tipo de lançamento ausente na extração do ERP.",
            "opened_days_ago": 11,
            "resolved_days_ago": 10,
        },
        {
            "external_key": "demo-inc-03",
            "pipeline_slug": "customers-crm-sync",
            "run_key": "demo-run-14",
            "category": "data_quality",
            "title": "Contatos CRM sem e-mail válido acima da baseline",
            "description": "7 registros recentes falharam na regra Pandera valid_email(email).",
            "severity": "medium",
            "status": "open",
            "root_cause": None,
            "opened_days_ago": 1,
            "resolved_days_ago": None,
        },
        {
            "external_key": "demo-inc-04",
            "pipeline_slug": "payments-reconciliation",
            "run_key": "demo-run-15",
            "category": "data_quality",
            "title": "Falha crítica na conciliação: 25 transações rejeitadas",
            "description": "Lote atual ultrapassou o threshold de quarentena (11.9% > 10%).",
            "severity": "critical",
            "status": "open",
            "root_cause": None,
            "opened_days_ago": 0,
            "resolved_days_ago": None,
        },
    ]


def seed_demo_data(
    session: Session,
    *,
    anchor_time: datetime | None = None,
    refresh_demo_dates: bool = False,
) -> dict[str, Any]:
    """Populate deterministic demo data idempotently across core Slice 1 tables."""
    settings = get_settings()
    effective_anchor = resolve_seed_anchor_time(anchor_time)
    updated_dates = 0
    created_counts: dict[str, int] = {
        "users": 0,
        "data_sources": 0,
        "source_csv_uploads": 0,
        "pipelines": 0,
        "pipeline_runs": 0,
        "quality_reports": 0,
        "quarantine_records": 0,
        "run_logs": 0,
        "incidents": 0,
    }

    # 1. Admin user (keyed by email)
    admin_email = settings.admin_email.strip().lower()
    admin_user = session.scalar(select(User).where(User.email == admin_email))
    if admin_user is None:
        admin_user = User(
            email=admin_email,
            password_hash=hash_password(settings.admin_password),
            full_name="DataOps Hub Admin",
            role="admin",
            is_active=True,
            created_at=effective_anchor - timedelta(days=30),
            updated_at=effective_anchor - timedelta(days=30),
        )
        session.add(admin_user)
        session.flush()
        created_counts["users"] += 1

    # 2. Data sources (keyed by slug) + idempotent persistent CSV uploads
    sources_by_slug: dict[str, DataSource] = {}
    for spec in _demo_sources_spec():
        source = session.scalar(select(DataSource).where(DataSource.slug == spec["slug"]))
        expected_last_tested_at = (
            effective_anchor - timedelta(days=1) if spec["source_type"] == "csv" else None
        )
        if source is None:
            source = DataSource(
                slug=spec["slug"],
                name=spec["name"],
                source_type=spec["source_type"],
                description=spec["description"],
                config_json=spec["config_json"],
                is_demo_seed=True,
                is_active=True,
                last_tested_at=expected_last_tested_at,
                last_test_status="ok" if spec["source_type"] == "csv" else None,
                created_at=effective_anchor - timedelta(days=20),
                updated_at=effective_anchor - timedelta(days=20),
            )
            session.add(source)
            session.flush()
            created_counts["data_sources"] += 1
        else:
            source_changed = False
            if not source.is_demo_seed:
                source.is_demo_seed = True
                source_changed = True
            if (
                refresh_demo_dates
                and source.is_demo_seed
                and source.source_type == "csv"
                and _timestamps_differ(source.last_tested_at, expected_last_tested_at)
            ):
                source.last_tested_at = expected_last_tested_at
                updated_dates += 1
                source_changed = True
            if source_changed:
                session.flush()

        seed_csv_filename = spec.get("seed_csv_filename")
        if seed_csv_filename and source.source_type == "csv":
            existing_upload = session.scalar(
                select(SourceCsvUpload).where(
                    SourceCsvUpload.data_source_id == source.id,
                    SourceCsvUpload.is_active.is_(True),
                )
            )
            if existing_upload is None:
                csv_bytes = _load_example_csv_bytes(str(seed_csv_filename))
                row_count = max(len(csv_bytes.decode("utf-8").splitlines()) - 1, 0)
                upload_time = effective_anchor - timedelta(days=19)
                session.add(
                    SourceCsvUpload(
                        data_source_id=source.id,
                        filename=str(seed_csv_filename),
                        content_sha256=hashlib.sha256(csv_bytes).hexdigest(),
                        size_bytes=len(csv_bytes),
                        row_count=row_count,
                        content_bytes=csv_bytes,
                        is_active=True,
                        storage_path=f"postgres://source_csv_uploads/{source.id}",
                        uploaded_by=admin_user.id,
                        uploaded_at=upload_time,
                        created_at=upload_time,
                    )
                )
                session.flush()
                created_counts["source_csv_uploads"] += 1

        sources_by_slug[source.slug] = source

    # 3. Pipelines (keyed by slug)
    pipelines_by_slug: dict[str, Pipeline] = {}
    schedule_base = max(datetime.now(UTC), effective_anchor)
    for spec in _demo_pipelines_spec():
        pipeline = session.scalar(select(Pipeline).where(Pipeline.slug == spec["slug"]))
        next_run_at = compute_next_run_at(
            spec["schedule_type"],
            spec["schedule_expr"],
            base_time=schedule_base,
        )
        if pipeline is None:
            pipeline = Pipeline(
                slug=spec["slug"],
                name=spec["name"],
                description=spec["description"],
                data_source_id=sources_by_slug[spec["source_slug"]].id,
                target_dataset=spec["target_dataset"],
                expected_schema_json=spec["expected_schema_json"],
                transform_rules_json=spec["transform_rules_json"],
                quality_rules_json=spec["quality_contract_json"],
                schedule_type=spec["schedule_type"],
                schedule_expr=spec["schedule_expr"],
                next_run_at=next_run_at,
                schedule_cron=spec["schedule_cron"],
                quality_contract_json=spec["quality_contract_json"],
                transformation_config_json=spec["transformation_config_json"],
                is_active=True,
                is_demo_seed=True,
                created_at=effective_anchor - timedelta(days=18),
                updated_at=effective_anchor - timedelta(days=18),
            )
            session.add(pipeline)
            session.flush()
            created_counts["pipelines"] += 1
        else:
            changed = False
            if not pipeline.is_demo_seed:
                pipeline.is_demo_seed = True
                changed = True
            if not pipeline.target_dataset or pipeline.target_dataset == "default_dataset":
                pipeline.target_dataset = spec["target_dataset"]
                changed = True
            if not pipeline.expected_schema_json:
                pipeline.expected_schema_json = spec["expected_schema_json"]
                changed = True
            if not pipeline.transform_rules_json:
                pipeline.transform_rules_json = spec["transform_rules_json"]
                changed = True
            if not pipeline.quality_rules_json:
                pipeline.quality_rules_json = spec["quality_contract_json"]
                changed = True
            if pipeline.next_run_at is None and spec["schedule_type"] != "manual":
                pipeline.schedule_type = spec["schedule_type"]
                pipeline.schedule_expr = spec["schedule_expr"]
                pipeline.next_run_at = next_run_at
                changed = True
            if changed:
                session.flush()
        pipelines_by_slug[pipeline.slug] = pipeline

    # 4. Historical pipeline runs + quality reports + run logs + quarantine records
    runs_by_key: dict[str, PipelineRun] = {}
    for idx, spec in enumerate(_demo_runs_spec(), start=1):
        run = session.scalar(select(PipelineRun).where(PipelineRun.external_key == spec["external_key"]))
        started_at = effective_anchor - timedelta(days=spec["days_ago"], hours=idx % 6)
        finished_at = started_at + timedelta(milliseconds=spec["duration_ms"])

        if run is None:
            run = PipelineRun(
                pipeline_id=pipelines_by_slug[spec["pipeline_slug"]].id,
                external_key=spec["external_key"],
                status=spec["status"],
                trigger_type="seed",
                triggered_by=admin_user.id,
                started_at=started_at,
                finished_at=finished_at,
                duration_ms=spec["duration_ms"],
                rows_extracted=spec["rows_extracted"],
                rows_processed=spec["rows_processed"],
                rows_loaded=spec["rows_processed"],
                rows_quarantined=spec["rows_quarantined"],
                error_summary=spec["error_summary"],
                created_at=started_at,
            )
            session.add(run)
            session.flush()
            created_counts["pipeline_runs"] += 1

            # Quality report (1 per run)
            total_rows = int(spec["rows_extracted"])
            invalid_rows = int(spec["rows_quarantined"])
            valid_rows = max(total_rows - invalid_rows, 0)
            score = round((valid_rows / total_rows) * 100.0, 2) if total_rows > 0 else 0.0
            is_drift_run = spec["external_key"] == "demo-run-06"
            drift_details: dict[str, Any] = (
                {
                    "detected": True,
                    "added_columns": [],
                    "missing_columns": ["currency"],
                    "type_changes": [],
                }
                if is_drift_run
                else {
                    "detected": False,
                    "added_columns": [],
                    "missing_columns": [],
                    "type_changes": [],
                }
            )
            duplicate_rows = 1 if invalid_rows >= 10 else 0
            null_violations = 1 if invalid_rows >= 7 else 0
            type_violations = min(2, invalid_rows) if invalid_rows > 0 else 0
            consistency_violations = max(invalid_rows - duplicate_rows - null_violations - type_violations, 0)
            session.add(
                QualityReport(
                    pipeline_run_id=run.id,
                    total_rows=total_rows,
                    valid_rows=valid_rows,
                    invalid_rows=invalid_rows,
                    duplicate_rows=duplicate_rows,
                    null_violations=null_violations,
                    type_violations=type_violations,
                    consistency_violations=consistency_violations,
                    schema_drift_detected=is_drift_run,
                    schema_drift_details=drift_details,
                    rule_results_json={
                        "engine": "pandera",
                        "policy": "quarantine_partial" if spec["status"] != "FAILED" else "fail_on_error",
                        "violations_by_rule": {
                            "duplicate": duplicate_rows,
                            "not_null": null_violations,
                            "format": type_violations,
                            "consistency": consistency_violations,
                        },
                    },
                    quality_score=score,
                    checks_summary_json={
                        "engine": "pandera",
                        "status": spec["status"],
                        "invalid_rows": invalid_rows,
                    },
                    created_at=finished_at,
                )
            )
            created_counts["quality_reports"] += 1

            # Run logs (extract + validate/finish)
            session.add(
                RunLog(
                    pipeline_run_id=run.id,
                    level="INFO",
                    stage="extract",
                    message=f"Extraídos {total_rows} registros da fonte configurada.",
                    context_json={"rows_extracted": total_rows},
                    logged_at=started_at,
                )
            )
            session.add(
                RunLog(
                    pipeline_run_id=run.id,
                    level="ERROR"
                    if spec["status"] == "FAILED"
                    else ("WARNING" if spec["status"] == "PARTIAL_SUCCESS" else "INFO"),
                    stage="validate",
                    message=(
                        spec["error_summary"]
                        if spec["error_summary"]
                        else f"Contrato Pandera aprovado com score {score}%."
                    ),
                    context_json={
                        "valid_rows": valid_rows,
                        "invalid_rows": invalid_rows,
                        "quality_score": score,
                    },
                    logged_at=finished_at,
                )
            )
            created_counts["run_logs"] += 2

            # Quarantine sample records for runs with invalid rows
            if invalid_rows > 0:
                sample_errors = [
                    (
                        2,
                        "valid_email",
                        "format",
                        "customer_email",
                        "Formato de e-mail inválido",
                        {"order_id": f"ORD-{2000 + idx}", "customer_email": "invalid-email"},
                    ),
                    (
                        3,
                        "positive_amount",
                        "consistency",
                        "amount",
                        "Valor monetário deve ser estritamente positivo",
                        {"order_id": f"ORD-{2100 + idx}", "amount": -150.0},
                    ),
                ]
                for row_num, rule_name, rule_type, col_name, err_msg, payload in sample_errors:
                    session.add(
                        QuarantineRecord(
                            pipeline_run_id=run.id,
                            row_number=row_num,
                            rule_name=rule_name,
                            rule_type=rule_type,
                            column_name=col_name,
                            error_message=err_msg,
                            raw_payload_json=payload,
                            created_at=finished_at,
                        )
                    )
                    created_counts["quarantine_records"] += 1

        else:
            if refresh_demo_dates:
                run_changed = False
                if _timestamps_differ(run.started_at, started_at):
                    run.started_at = started_at
                    run_changed = True
                if _timestamps_differ(run.finished_at, finished_at):
                    run.finished_at = finished_at
                    run_changed = True
                if _timestamps_differ(run.created_at, started_at):
                    run.created_at = started_at
                    run_changed = True
                if run_changed:
                    updated_dates += 1

                quality_report = session.scalar(
                    select(QualityReport).where(QualityReport.pipeline_run_id == run.id)
                )
                if quality_report is not None and _timestamps_differ(quality_report.created_at, finished_at):
                    quality_report.created_at = finished_at
                    updated_dates += 1

                for run_log in session.scalars(select(RunLog).where(RunLog.pipeline_run_id == run.id)).all():
                    target_logged_at = started_at if run_log.stage == "extract" else finished_at
                    if _timestamps_differ(run_log.logged_at, target_logged_at):
                        run_log.logged_at = target_logged_at
                        updated_dates += 1

                for quarantine_record in session.scalars(
                    select(QuarantineRecord).where(QuarantineRecord.pipeline_run_id == run.id)
                ).all():
                    if _timestamps_differ(quarantine_record.created_at, finished_at):
                        quarantine_record.created_at = finished_at
                        updated_dates += 1

        runs_by_key[spec["external_key"]] = run

    # 5. Operational incidents (open + resolved, keyed by external_key)
    for spec in _demo_incidents_spec():
        existing_inc = session.scalar(select(Incident).where(Incident.external_key == spec["external_key"]))
        opened_at = effective_anchor - timedelta(days=spec["opened_days_ago"])
        resolved_at = (
            effective_anchor - timedelta(days=spec["resolved_days_ago"])
            if spec["resolved_days_ago"] is not None
            else None
        )
        target_updated_at = resolved_at or opened_at
        if existing_inc is None:
            linked_run = runs_by_key.get(spec["run_key"])
            session.add(
                Incident(
                    external_key=spec["external_key"],
                    pipeline_id=pipelines_by_slug[spec["pipeline_slug"]].id,
                    pipeline_run_id=linked_run.id if linked_run is not None else None,
                    category=spec["category"],
                    title=spec["title"],
                    description=spec["description"],
                    severity=spec["severity"],
                    status=spec["status"],
                    root_cause=spec["root_cause"],
                    opened_at=opened_at,
                    resolved_at=resolved_at,
                    resolved_by=admin_user.id if resolved_at is not None else None,
                    created_at=opened_at,
                    updated_at=target_updated_at,
                )
            )
            created_counts["incidents"] += 1
        elif refresh_demo_dates:
            inc_changed = False
            if _timestamps_differ(existing_inc.opened_at, opened_at):
                existing_inc.opened_at = opened_at
                inc_changed = True
            if _timestamps_differ(existing_inc.resolved_at, resolved_at):
                existing_inc.resolved_at = resolved_at
                inc_changed = True
            if _timestamps_differ(existing_inc.created_at, opened_at):
                existing_inc.created_at = opened_at
                inc_changed = True
            if _timestamps_differ(existing_inc.updated_at, target_updated_at):
                existing_inc.updated_at = target_updated_at
                inc_changed = True
            if inc_changed:
                existing_inc.updated_at = target_updated_at
                updated_dates += 1

    session.flush()
    return {"status": "ok", "created": created_counts, "updated_dates": updated_dates}


def parse_cli_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for ``python -m app.services.seed_service``."""
    parser = argparse.ArgumentParser(
        prog="python -m app.services.seed_service",
        description="Populate deterministic demo data idempotently.",
    )
    parser.add_argument(
        "--refresh-dates",
        action="store_true",
        help="Re-anchor timestamps of existing demo seed records to the current anchor time.",
    )
    return parser.parse_args([] if argv is None else list(argv))


def main(argv: Sequence[str] | None = None) -> None:
    """CLI entrypoint: python -m app.services.seed_service [--refresh-dates]."""
    args = parse_cli_args(sys.argv[1:] if argv is None else argv)
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)
    session_factory = get_session_factory()
    with session_factory() as session:
        result = seed_demo_data(session, refresh_demo_dates=args.refresh_dates)
        session.commit()
    logger.info("Demo seed completed", extra={"seed_result": result})


if __name__ == "__main__":
    main()
