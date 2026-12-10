"""Anonymous log of searches on the public car search.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-10
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "search_log",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("model", sa.String(80)),
        sa.Column("price_max", sa.Integer()),
        sa.Column("year_min", sa.Integer()),
        sa.Column("miles_max", sa.Integer()),
        sa.Column("city", sa.String(80)),
        sa.Column("ref", sa.String(60)),
        sa.Column("results", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index("ix_search_log_at", "search_log", ["at"])


def downgrade() -> None:
    op.drop_index("ix_search_log_at", table_name="search_log")
    op.drop_table("search_log")
