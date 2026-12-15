"""Add related_group_key column to accounting_records for approved related-record groups.

Revision ID: 0002_add_related_group_key
Revises: 0001_initial_schema
Create Date: 2026-12-15
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0002_add_related_group_key"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_columns = {col["name"] for col in inspector.get_columns("accounting_records")}
    if "related_group_key" not in existing_columns:
        op.add_column(
            "accounting_records",
            sa.Column("related_group_key", sa.String(length=120), nullable=True),
        )
    existing_indexes = {idx["name"] for idx in inspector.get_indexes("accounting_records")}
    if "ix_accounting_records_related_group_key" not in existing_indexes:
        op.create_index(
            "ix_accounting_records_related_group_key",
            "accounting_records",
            ["related_group_key"],
            unique=False,
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_indexes = {idx["name"] for idx in inspector.get_indexes("accounting_records")}
    if "ix_accounting_records_related_group_key" in existing_indexes:
        op.drop_index("ix_accounting_records_related_group_key", table_name="accounting_records")
    existing_columns = {col["name"] for col in inspector.get_columns("accounting_records")}
    if "related_group_key" in existing_columns:
        with op.batch_alter_table("accounting_records") as batch_op:
            batch_op.drop_column("related_group_key")
