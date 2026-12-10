"""Intent posts: public posts where people say they want to buy or sell a car.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-10
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "intent_posts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("url", sa.String(800), nullable=False),
        sa.Column("domain", sa.String(120), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("snippet", sa.Text(), nullable=False),
        sa.Column("published_at", TS, nullable=True),
        sa.Column("found_at", TS, nullable=False),
        sa.Column("query", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("model", sa.String(80), nullable=True),
        sa.Column("budget", sa.Integer(), nullable=True),
        sa.Column("place", sa.String(80), nullable=True),
        sa.Column("score", sa.Integer(), nullable=False),
        sa.Column("reasons", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("lead_id", sa.Integer(), sa.ForeignKey("buyer_leads.id"), nullable=True),
        sa.Column("alerted", sa.Boolean(), nullable=False),
        sa.UniqueConstraint("url", name="uq_intent_url"),
    )
    op.create_index("ix_intent_score", "intent_posts", ["score"])


def downgrade() -> None:
    op.drop_index("ix_intent_score", table_name="intent_posts")
    op.drop_table("intent_posts")
