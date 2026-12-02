"""Slice 4 schema evolution: quality metrics/drift, quarantine rule_type, and incident category/resolved_by.

Revision ID: 0004_slice4_quality_incidents
Revises: 0003_slice3_pipelines_queue
Create Date: 2026-12-02 10:30:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0004_slice4_quality_incidents"
down_revision: str | Sequence[str] | None = "0003_slice3_pipelines_queue"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _json_type() -> sa.JSON:
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def _backfill_on_upgrade(bind: sa.Connection) -> None:
    bind.execute(
        sa.text(
            "UPDATE quarantine_records SET rule_type = CASE "
            "WHEN rule_name IN ('not_null', 'duplicate', 'type_mismatch', 'format', 'consistency', "
            "'schema_drift') THEN rule_name "
            "WHEN rule_name LIKE '%email%' OR rule_name LIKE '%format%' THEN 'format' "
            "WHEN rule_name LIKE '%amount%' OR rule_name LIKE '%positive%' THEN 'consistency' "
            "WHEN rule_name LIKE '%dup%' OR rule_name LIKE '%unique%' THEN 'duplicate' "
            "WHEN rule_name LIKE '%null%' THEN 'not_null' "
            "ELSE 'consistency' END "
            "WHERE rule_type = 'unknown'"
        )
    )
    bind.execute(
        sa.text(
            "UPDATE incidents SET category = CASE "
            "WHEN LOWER(title) LIKE '%schema drift%' THEN 'schema_drift' "
            "WHEN LOWER(title) LIKE '%quarentena%' OR LOWER(title) LIKE '%e-mail%' "
            "OR LOWER(title) LIKE '%rejeitad%' THEN 'data_quality' "
            "ELSE 'pipeline_failure' END "
            "WHERE category = 'pipeline_failure'"
        )
    )
    # Deduplicate historical incidents colliding on (pipeline_run_id, category) before creating
    # uq_incidents_run_category, deterministically preserving the oldest row (created_at ASC, id ASC).
    bind.execute(
        sa.text(
            "DELETE FROM incidents "
            "WHERE id IN ("
            "  SELECT id FROM ("
            "    SELECT id, ROW_NUMBER() OVER ("
            "      PARTITION BY pipeline_run_id, category "
            "      ORDER BY created_at ASC, id ASC"
            "    ) AS rn "
            "    FROM incidents "
            "    WHERE pipeline_run_id IS NOT NULL"
            "  ) AS dup "
            "  WHERE rn > 1"
            ")"
        )
    )


def upgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"

    # 1. quality_reports: granular violation counters, schema drift, and rule_results_json
    op.add_column(
        "quality_reports",
        sa.Column("duplicate_rows", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "quality_reports",
        sa.Column("null_violations", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "quality_reports",
        sa.Column("type_violations", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "quality_reports",
        sa.Column("consistency_violations", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "quality_reports",
        sa.Column("schema_drift_detected", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "quality_reports",
        sa.Column(
            "schema_drift_details",
            _json_type(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )
    op.add_column(
        "quality_reports",
        sa.Column(
            "rule_results_json",
            _json_type(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )

    # 2. quarantine_records: structured rule_type + composite filter index
    op.add_column(
        "quarantine_records",
        sa.Column("rule_type", sa.String(length=64), nullable=False, server_default="unknown"),
    )
    op.create_index(
        "ix_quarantine_records_run_rule_type",
        "quarantine_records",
        ["pipeline_run_id", "rule_type"],
        unique=False,
    )

    # 3. incidents: category, resolved_by FK, and idempotency unique index on (pipeline_run_id, category)
    op.add_column(
        "incidents",
        sa.Column("category", sa.String(length=64), nullable=False, server_default="pipeline_failure"),
    )
    if is_sqlite:
        with op.batch_alter_table("incidents") as batch_op:
            batch_op.add_column(sa.Column("resolved_by", sa.Uuid(), nullable=True))
            batch_op.create_foreign_key(
                "fk_incidents_resolved_by_users",
                "users",
                ["resolved_by"],
                ["id"],
                ondelete="SET NULL",
            )
    else:
        op.add_column(
            "incidents",
            sa.Column(
                "resolved_by",
                sa.Uuid(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
        )

    _backfill_on_upgrade(bind)

    op.create_index("ix_incidents_category", "incidents", ["category"], unique=False)
    op.create_index(
        "uq_incidents_run_category",
        "incidents",
        ["pipeline_run_id", "category"],
        unique=True,
        postgresql_where=sa.text("pipeline_run_id IS NOT NULL"),
        sqlite_where=sa.text("pipeline_run_id IS NOT NULL"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"

    op.drop_index("uq_incidents_run_category", table_name="incidents")
    op.drop_index("ix_incidents_category", table_name="incidents")
    if is_sqlite:
        with op.batch_alter_table("incidents") as batch_op:
            batch_op.drop_constraint("fk_incidents_resolved_by_users", type_="foreignkey")
            batch_op.drop_column("resolved_by")
            batch_op.drop_column("category")
    else:
        op.drop_column("incidents", "resolved_by")
        op.drop_column("incidents", "category")

    op.drop_index("ix_quarantine_records_run_rule_type", table_name="quarantine_records")
    if is_sqlite:
        with op.batch_alter_table("quarantine_records") as batch_op:
            batch_op.drop_column("rule_type")
    else:
        op.drop_column("quarantine_records", "rule_type")

    if is_sqlite:
        with op.batch_alter_table("quality_reports") as batch_op:
            batch_op.drop_column("rule_results_json")
            batch_op.drop_column("schema_drift_details")
            batch_op.drop_column("schema_drift_detected")
            batch_op.drop_column("consistency_violations")
            batch_op.drop_column("type_violations")
            batch_op.drop_column("null_violations")
            batch_op.drop_column("duplicate_rows")
    else:
        op.drop_column("quality_reports", "rule_results_json")
        op.drop_column("quality_reports", "schema_drift_details")
        op.drop_column("quality_reports", "schema_drift_detected")
        op.drop_column("quality_reports", "consistency_violations")
        op.drop_column("quality_reports", "type_violations")
        op.drop_column("quality_reports", "null_violations")
        op.drop_column("quality_reports", "duplicate_rows")
