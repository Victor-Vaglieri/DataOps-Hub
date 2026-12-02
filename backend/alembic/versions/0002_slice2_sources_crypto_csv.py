"""Slice 2 schema evolution: AES-256-GCM credentials, demo seed flag, test status, and persistent CSV bytes.

Revision ID: 0002_slice2_sources_crypto_csv
Revises: 0001_initial_schema
Create Date: 2026-12-01 12:00:00
"""

from __future__ import annotations

import base64
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0002_slice2_sources_crypto_csv"
down_revision: str | Sequence[str] | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _json_type() -> sa.JSON:
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def _preserve_legacy_credentials_on_upgrade(bind: sa.Connection) -> None:
    """Copy legacy encrypted_credentials (TEXT) into credentials_encrypted (BYTEA/BLOB) before drop."""
    inspector = sa.inspect(bind)
    column_names = {col["name"] for col in inspector.get_columns("data_sources")}
    if "encrypted_credentials" not in column_names:
        return

    if bind.dialect.name == "postgresql":
        bind.execute(
            sa.text(
                "UPDATE data_sources "
                "SET credentials_encrypted = convert_to(encrypted_credentials, 'UTF8') "
                "WHERE credentials_encrypted IS NULL AND encrypted_credentials IS NOT NULL"
            )
        )
    else:
        bind.execute(
            sa.text(
                "UPDATE data_sources "
                "SET credentials_encrypted = CAST(encrypted_credentials AS BLOB) "
                "WHERE credentials_encrypted IS NULL AND encrypted_credentials IS NOT NULL"
            )
        )


def _restore_legacy_credentials_on_downgrade(bind: sa.Connection) -> None:
    """Copy credentials_encrypted (BYTEA/BLOB) back into encrypted_credentials (TEXT) before drop."""
    rows = bind.execute(
        sa.text(
            "SELECT id, credentials_encrypted FROM data_sources "
            "WHERE encrypted_credentials IS NULL AND credentials_encrypted IS NOT NULL"
        )
    ).all()
    for row_id, raw_blob in rows:
        blob_bytes = bytes(raw_blob)
        try:
            restored_text = blob_bytes.decode("utf-8")
        except UnicodeDecodeError:
            restored_text = "base64:" + base64.b64encode(blob_bytes).decode("ascii")
        bind.execute(
            sa.text("UPDATE data_sources SET encrypted_credentials = :val WHERE id = :row_id"),
            {"val": restored_text, "row_id": row_id},
        )


def upgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"

    # data_sources: add binary AES-256-GCM credentials & Slice 2 columns before dropping legacy column
    op.add_column("data_sources", sa.Column("credentials_encrypted", sa.LargeBinary(), nullable=True))
    op.add_column(
        "data_sources",
        sa.Column("credentials_key_version", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column(
        "data_sources",
        sa.Column("credential_keys_json", _json_type(), nullable=False, server_default=sa.text("'[]'")),
    )
    op.add_column(
        "data_sources",
        sa.Column("is_demo_seed", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "data_sources",
        sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "data_sources",
        sa.Column("last_test_status", sa.String(length=32), nullable=True),
    )

    # Preserve existing legacy credentials before dropping encrypted_credentials
    _preserve_legacy_credentials_on_upgrade(bind)

    if is_sqlite:
        with op.batch_alter_table("data_sources") as batch_op:
            batch_op.drop_column("encrypted_credentials")
    else:
        op.drop_column("data_sources", "encrypted_credentials")

    # source_csv_uploads: stateless BYTEA storage + active version rotation
    op.add_column(
        "source_csv_uploads",
        sa.Column("content_bytes", sa.LargeBinary(), nullable=False, server_default=sa.text("''")),
    )
    op.add_column(
        "source_csv_uploads",
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.add_column(
        "source_csv_uploads",
        sa.Column(
            "uploaded_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )

    if is_sqlite:
        with op.batch_alter_table("source_csv_uploads") as batch_op:
            batch_op.alter_column("storage_path", existing_type=sa.String(length=512), nullable=True)
    else:
        op.alter_column(
            "source_csv_uploads", "storage_path", existing_type=sa.String(length=512), nullable=True
        )

    op.create_index(
        "uq_source_csv_uploads_one_active",
        "source_csv_uploads",
        ["data_source_id"],
        unique=True,
        postgresql_where=sa.text("is_active = true"),
        sqlite_where=sa.text("is_active = 1"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"

    op.drop_index("uq_source_csv_uploads_one_active", table_name="source_csv_uploads")
    bind.execute(
        sa.text(
            "UPDATE source_csv_uploads "
            "SET storage_path = 'postgres://source_csv_uploads' "
            "WHERE storage_path IS NULL"
        )
    )
    if is_sqlite:
        with op.batch_alter_table("source_csv_uploads") as batch_op:
            batch_op.alter_column("storage_path", existing_type=sa.String(length=512), nullable=False)
            batch_op.drop_column("uploaded_at")
            batch_op.drop_column("is_active")
            batch_op.drop_column("content_bytes")
    else:
        op.alter_column(
            "source_csv_uploads", "storage_path", existing_type=sa.String(length=512), nullable=False
        )
        op.drop_column("source_csv_uploads", "uploaded_at")
        op.drop_column("source_csv_uploads", "is_active")
        op.drop_column("source_csv_uploads", "content_bytes")

    # Re-add legacy column and preserve credentials_encrypted back into encrypted_credentials
    op.add_column("data_sources", sa.Column("encrypted_credentials", sa.Text(), nullable=True))
    _restore_legacy_credentials_on_downgrade(bind)

    if is_sqlite:
        with op.batch_alter_table("data_sources") as batch_op:
            batch_op.drop_column("last_test_status")
            batch_op.drop_column("last_tested_at")
            batch_op.drop_column("is_demo_seed")
            batch_op.drop_column("credential_keys_json")
            batch_op.drop_column("credentials_key_version")
            batch_op.drop_column("credentials_encrypted")
    else:
        op.drop_column("data_sources", "last_test_status")
        op.drop_column("data_sources", "last_tested_at")
        op.drop_column("data_sources", "is_demo_seed")
        op.drop_column("data_sources", "credential_keys_json")
        op.drop_column("data_sources", "credentials_key_version")
        op.drop_column("data_sources", "credentials_encrypted")
