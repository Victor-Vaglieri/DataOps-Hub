"""Slice 5 schema evolution: structured read-only AI audit columns on ai_audit_logs.

Revision ID: 0005_slice5_ai_audit_logs
Revises: 0004_slice4_quality_incidents
Create Date: 2026-12-02 12:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0005_slice5_ai_audit_logs"
down_revision: str | Sequence[str] | None = "0004_slice4_quality_incidents"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _json_type() -> sa.JSON:
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def _backfill_on_upgrade(bind: sa.Connection) -> None:
    bind.execute(
        sa.text("UPDATE ai_audit_logs SET question_sanitized = prompt_summary WHERE question_sanitized = ''")
    )
    bind.execute(
        sa.text(
            "UPDATE ai_audit_logs SET actor_type = 'admin' WHERE user_id IS NOT NULL AND actor_type = 'demo'"
        )
    )


def upgrade() -> None:
    bind = op.get_bind()

    op.add_column(
        "ai_audit_logs",
        sa.Column("actor_type", sa.String(length=32), nullable=False, server_default="demo"),
    )
    op.add_column(
        "ai_audit_logs",
        sa.Column("question_sanitized", sa.Text(), nullable=False, server_default=""),
    )
    op.add_column(
        "ai_audit_logs",
        sa.Column(
            "tools_called_json",
            _json_type(),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
    )
    op.add_column(
        "ai_audit_logs",
        sa.Column(
            "token_usage_json",
            _json_type(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )

    _backfill_on_upgrade(bind)

    op.create_index("ix_ai_audit_logs_actor_type", "ai_audit_logs", ["actor_type"], unique=False)
    op.create_index("ix_ai_audit_logs_provider", "ai_audit_logs", ["provider"], unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"

    op.drop_index("ix_ai_audit_logs_provider", table_name="ai_audit_logs")
    op.drop_index("ix_ai_audit_logs_actor_type", table_name="ai_audit_logs")

    if is_sqlite:
        with op.batch_alter_table("ai_audit_logs") as batch_op:
            batch_op.drop_column("token_usage_json")
            batch_op.drop_column("tools_called_json")
            batch_op.drop_column("question_sanitized")
            batch_op.drop_column("actor_type")
    else:
        op.drop_column("ai_audit_logs", "token_usage_json")
        op.drop_column("ai_audit_logs", "tools_called_json")
        op.drop_column("ai_audit_logs", "question_sanitized")
        op.drop_column("ai_audit_logs", "actor_type")
