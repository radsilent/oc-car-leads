"""Buyer leads: people asking for help buying, selling or trading in a car.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-10
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "buyer_leads",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("channel", sa.String(60), nullable=True),
        sa.Column("listing_id", sa.Integer(), sa.ForeignKey("listings.id"), nullable=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("email", sa.String(200), nullable=True),
        sa.Column("phone", sa.String(40), nullable=True),
        sa.Column("zip", sa.String(10), nullable=True),
        sa.Column("wanted_make", sa.String(60), nullable=True),
        sa.Column("wanted_model", sa.String(80), nullable=True),
        sa.Column("year_min", sa.Integer(), nullable=True),
        sa.Column("mileage_max", sa.Integer(), nullable=True),
        sa.Column("budget_max", sa.Integer(), nullable=True),
        sa.Column("timeline", sa.String(20), nullable=True),
        sa.Column("has_trade_in", sa.Boolean(), nullable=False),
        sa.Column("trade_vehicle", sa.String(160), nullable=True),
        sa.Column("trade_mileage", sa.Integer(), nullable=True),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("consent_contact", sa.Boolean(), nullable=False),
        sa.Column("consent_text", sa.Text(), nullable=False),
        sa.Column("consent_at", TS, nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("alerted", sa.Boolean(), nullable=False),
    )
    op.create_index("ix_buyer_leads_status", "buyer_leads", ["status"])
    op.create_index("ix_buyer_leads_created", "buyer_leads", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_buyer_leads_created", table_name="buyer_leads")
    op.drop_index("ix_buyer_leads_status", table_name="buyer_leads")
    op.drop_table("buyer_leads")
