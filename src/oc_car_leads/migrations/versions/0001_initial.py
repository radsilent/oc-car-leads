"""Initial schema: listings, price history, runs, notifications, meta.

Revision ID: 0001
Revises:
Create Date: 2026-12-10
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "listings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("source", sa.String(40), nullable=False),
        sa.Column("source_listing_id", sa.String(120), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("vin", sa.String(17), nullable=True),
        sa.Column("year", sa.Integer(), nullable=True),
        sa.Column("make", sa.String(60), nullable=True),
        sa.Column("model", sa.String(80), nullable=True),
        sa.Column("trim", sa.String(160), nullable=True),
        sa.Column("mileage", sa.Integer(), nullable=True),
        sa.Column("price", sa.Integer(), nullable=True),
        sa.Column("condition", sa.String(10), nullable=True),
        sa.Column("seller_name", sa.String(200), nullable=True),
        sa.Column("seller_type", sa.String(10), nullable=False),
        sa.Column("city", sa.String(80), nullable=True),
        sa.Column("state", sa.String(20), nullable=True),
        sa.Column("zip", sa.String(10), nullable=True),
        sa.Column("distance_miles", sa.Float(), nullable=True),
        sa.Column("search_zip", sa.String(10), nullable=True),
        sa.Column("deal_badge", sa.String(20), nullable=True),
        sa.Column("market_estimate", sa.Integer(), nullable=True),
        sa.Column("days_on_market", sa.Integer(), nullable=True),
        sa.Column("photo_url", sa.Text(), nullable=True),
        sa.Column("first_seen", TS, nullable=False),
        sa.Column("last_seen", TS, nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("duplicate_of_id", sa.Integer(), sa.ForeignKey("listings.id"), nullable=True),
        sa.Column("lead_score", sa.Integer(), nullable=False),
        sa.Column("lead_tier", sa.String(10), nullable=True),
        sa.Column("deal_reasons", sa.JSON(), nullable=False),
        sa.Column("below_market_pct", sa.Float(), nullable=True),
        sa.Column("comparable_median", sa.Integer(), nullable=True),
        sa.Column("scored_at", TS, nullable=True),
        sa.Column("lead_status", sa.String(20), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("alerted_price", sa.Integer(), nullable=True),
        sa.UniqueConstraint("source", "source_listing_id", name="uq_listing_source_id"),
    )
    op.create_index("ix_listings_vin", "listings", ["vin"])
    op.create_index("ix_listings_tier", "listings", ["lead_tier"])
    op.create_index("ix_listings_make_model_year", "listings", ["make", "model", "year"])

    op.create_table(
        "price_history",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "listing_id",
            sa.Integer(),
            sa.ForeignKey("listings.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("price", sa.Integer(), nullable=False),
        sa.Column("seen_at", TS, nullable=False),
    )
    op.create_index("ix_price_history_listing", "price_history", ["listing_id", "seen_at"])

    op.create_table(
        "runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("started_at", TS, nullable=False),
        sa.Column("finished_at", TS, nullable=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("listings_seen", sa.Integer(), nullable=False),
        sa.Column("new_listings", sa.Integer(), nullable=False),
        sa.Column("price_drops", sa.Integer(), nullable=False),
        sa.Column("removed", sa.Integer(), nullable=False),
        sa.Column("emails_sent", sa.Integer(), nullable=False),
        sa.Column("source_stats", sa.JSON(), nullable=False),
        sa.Column("errors", sa.JSON(), nullable=False),
    )

    op.create_table(
        "notifications",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "listing_id",
            sa.Integer(),
            sa.ForeignKey("listings.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("price", sa.Integer(), nullable=True),
        sa.Column("sent_at", TS, nullable=False),
    )
    op.create_index("ix_notifications_listing", "notifications", ["listing_id"])

    op.create_table(
        "meta",
        sa.Column("key", sa.String(60), primary_key=True),
        sa.Column("value", sa.Text(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("meta")
    op.drop_index("ix_notifications_listing", table_name="notifications")
    op.drop_table("notifications")
    op.drop_table("runs")
    op.drop_index("ix_price_history_listing", table_name="price_history")
    op.drop_table("price_history")
    op.drop_index("ix_listings_make_model_year", table_name="listings")
    op.drop_index("ix_listings_tier", table_name="listings")
    op.drop_index("ix_listings_vin", table_name="listings")
    op.drop_table("listings")
