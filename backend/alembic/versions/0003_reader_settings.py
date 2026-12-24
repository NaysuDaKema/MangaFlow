"""reader_settings_per_series

Revision ID: 0003_reader_settings
Revises: 0002_v2_tables
Create Date: 2026-12-24 16:15:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_reader_settings"
down_revision: str | None = "0002_v2_tables"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the per-series reader settings table (CONTRACTS.md section 2.7)."""
    op.create_table(
        "reader_settings_per_series",
        sa.Column("profile_id", sa.String(length=64), nullable=False),
        sa.Column("title_id", sa.String(length=255), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=True),
        sa.Column("fit", sa.String(length=16), nullable=True),
        sa.Column("brightness", sa.Float(), nullable=True),
        sa.Column("rtl", sa.Boolean(), nullable=True),
        sa.Column("preload_count", sa.Integer(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["profile_id"], ["users_local.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("profile_id", "title_id"),
    )


def downgrade() -> None:
    """Drop the per-series reader settings table."""
    op.drop_table("reader_settings_per_series")
