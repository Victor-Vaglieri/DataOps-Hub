"""Slice 3 schema evolution: pipeline contracts/schedules, run idempotency, and job queue leases.

Revision ID: 0003_slice3_pipelines_queue
Revises: 0002_slice2_sources_crypto_csv
Create Date: 2026-12-01 18:00:00
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_slice3_pipelines_queue"
down_revision: str | Sequence[str] | None = "0002_slice2_sources_crypto_csv"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DATASET_SANITIZE_RE = re.compile(r"[^a-z0-9_]+")


def _json_type() -> sa.JSON:
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def _sanitize_dataset_name(slug: str) -> str:
    cleaned = _DATASET_SANITIZE_RE.sub("_", slug.strip().lower()).strip("_")
    if not cleaned or not cleaned[0].isalpha():
        cleaned = f"ds_{cleaned or 'default'}"
    if len(cleaned) < 2:
        cleaned = f"{cleaned}_ds"
    return cleaned[:63]


def _backfill_pipelines_on_upgrade(bind: sa.Connection) -> None:
    rows = bind.execute(
        sa.text(
            "SELECT id, slug, schedule_cron, quality_contract_json, transformation_config_json "
            "FROM pipelines"
        )
    ).all()
    for row_id, slug, schedule_cron, quality_contract, transform_cfg in rows:
        dataset_name = _sanitize_dataset_name(str(slug or "default_dataset"))
        sched_type = "cron" if schedule_cron else "manual"
        bind.execute(
            sa.text(
                "UPDATE pipelines SET "
                "target_dataset = :target_dataset, "
                "schedule_type = :schedule_type, "
                "schedule_expr = :schedule_expr "
                "WHERE id = :row_id"
            ),
            {
                "target_dataset": dataset_name,
                "schedule_type": sched_type,
                "schedule_expr": schedule_cron,
                "row_id": row_id,
            },
        )
        if quality_contract is not None:
            bind.execute(
                sa.text(
                    "UPDATE pipelines SET quality_rules_json = quality_contract_json WHERE id = :row_id"
                ),
                {"row_id": row_id},
            )
        if transform_cfg is not None:
            bind.execute(
                sa.text(
                    "UPDATE pipelines SET transform_rules_json = transformation_config_json WHERE id = :row_id"
                ),
                {"row_id": row_id},
            )


def upgrade() -> None:
    bind = op.get_bind()

    # 1. pipelines: Slice 3 target_dataset, schemas/rules, schedule fields, demo seed flag
    op.add_column(
        "pipelines",
        sa.Column("target_dataset", sa.String(length=64), nullable=False, server_default="default_dataset"),
    )
    op.add_column(
        "pipelines",
        sa.Column("expected_schema_json", _json_type(), nullable=False, server_default=sa.text("'{}'")),
    )
    op.add_column(
        "pipelines",
        sa.Column("transform_rules_json", _json_type(), nullable=False, server_default=sa.text("'{}'")),
    )
    op.add_column(
        "pipelines",
        sa.Column("quality_rules_json", _json_type(), nullable=False, server_default=sa.text("'{}'")),
    )
    op.add_column(
        "pipelines",
        sa.Column("schedule_type", sa.String(length=32), nullable=False, server_default="manual"),
    )
    op.add_column("pipelines", sa.Column("schedule_expr", sa.String(length=100), nullable=True))
    op.add_column("pipelines", sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "pipelines",
        sa.Column("is_demo_seed", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_index("ix_pipelines_next_run_at", "pipelines", ["next_run_at"], unique=False)

    _backfill_pipelines_on_upgrade(bind)

    # 2. pipeline_runs: idempotency_key, attempt counter, rows_loaded
    op.add_column("pipeline_runs", sa.Column("idempotency_key", sa.String(length=255), nullable=True))
    op.add_column(
        "pipeline_runs",
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column(
        "pipeline_runs",
        sa.Column("rows_loaded", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index(
        "ix_pipeline_runs_idempotency_key", "pipeline_runs", ["idempotency_key"], unique=True
    )
    bind.execute(sa.text("UPDATE pipeline_runs SET rows_loaded = rows_processed WHERE rows_loaded = 0"))

    # 3. job_queue: lease fields (leased_by, leased_until, last_error) + stale lease index
    op.add_column("job_queue", sa.Column("leased_by", sa.String(length=128), nullable=True))
    op.add_column("job_queue", sa.Column("leased_until", sa.DateTime(timezone=True), nullable=True))
    op.add_column("job_queue", sa.Column("last_error", sa.Text(), nullable=True))
    op.create_index("ix_job_queue_leased_until", "job_queue", ["leased_until"], unique=False)
    op.create_index(
        "idx_job_queue_stale_lease",
        "job_queue",
        [sa.text("leased_until ASC")],
        unique=False,
        postgresql_where=sa.text("status = 'LEASED'"),
        sqlite_where=sa.text("status = 'LEASED'"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"

    # Preserve schedule_expr back to schedule_cron for cron pipelines before drop
    bind.execute(
        sa.text(
            "UPDATE pipelines SET schedule_cron = schedule_expr "
            "WHERE schedule_type = 'cron' AND schedule_expr IS NOT NULL"
        )
    )
    bind.execute(
        sa.text("UPDATE pipeline_runs SET rows_processed = rows_loaded WHERE rows_processed = 0")
    )

    op.drop_index("idx_job_queue_stale_lease", table_name="job_queue")
    op.drop_index("ix_job_queue_leased_until", table_name="job_queue")
    if is_sqlite:
        with op.batch_alter_table("job_queue") as batch_op:
            batch_op.drop_column("last_error")
            batch_op.drop_column("leased_until")
            batch_op.drop_column("leased_by")
    else:
        op.drop_column("job_queue", "last_error")
        op.drop_column("job_queue", "leased_until")
        op.drop_column("job_queue", "leased_by")

    op.drop_index("ix_pipeline_runs_idempotency_key", table_name="pipeline_runs")
    if is_sqlite:
        with op.batch_alter_table("pipeline_runs") as batch_op:
            batch_op.drop_column("rows_loaded")
            batch_op.drop_column("attempt")
            batch_op.drop_column("idempotency_key")
    else:
        op.drop_column("pipeline_runs", "rows_loaded")
        op.drop_column("pipeline_runs", "attempt")
        op.drop_column("pipeline_runs", "idempotency_key")

    op.drop_index("ix_pipelines_next_run_at", table_name="pipelines")
    if is_sqlite:
        with op.batch_alter_table("pipelines") as batch_op:
            batch_op.drop_column("is_demo_seed")
            batch_op.drop_column("next_run_at")
            batch_op.drop_column("schedule_expr")
            batch_op.drop_column("schedule_type")
            batch_op.drop_column("quality_rules_json")
            batch_op.drop_column("transform_rules_json")
            batch_op.drop_column("expected_schema_json")
            batch_op.drop_column("target_dataset")
    else:
        op.drop_column("pipelines", "is_demo_seed")
        op.drop_column("pipelines", "next_run_at")
        op.drop_column("pipelines", "schedule_expr")
        op.drop_column("pipelines", "schedule_type")
        op.drop_column("pipelines", "quality_rules_json")
        op.drop_column("pipelines", "transform_rules_json")
        op.drop_column("pipelines", "expected_schema_json")
        op.drop_column("pipelines", "target_dataset")
