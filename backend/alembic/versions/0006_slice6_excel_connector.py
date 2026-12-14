"""Slice 6 schema evolution: file_format column on source_csv_uploads for Excel .xlsx uploads.

Revision ID: 0006_slice6_excel_connector
Revises: 0005_slice5_ai_audit_logs
Create Date: 2026-12-14 12:00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0006_slice6_excel_connector"
down_revision: str | Sequence[str] | None = "0005_slice5_ai_audit_logs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "source_csv_uploads",
        sa.Column("file_format", sa.String(length=16), nullable=False, server_default="csv"),
    )


def downgrade() -> None:
    with op.batch_alter_table("source_csv_uploads") as batch_op:
        batch_op.drop_column("file_format")
