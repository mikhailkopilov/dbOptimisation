"""Initial schema for the local accounting-data cleanup MVP.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-13
"""

from accounting_db.models import Base
from alembic import op

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    Base.metadata.create_all(bind=op.get_bind())


def downgrade() -> None:
    Base.metadata.drop_all(bind=op.get_bind())
