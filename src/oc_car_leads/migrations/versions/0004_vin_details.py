"""Listing details from the NHTSA VIN decoder.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-10
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

COLUMNS: list[tuple[str, Any]] = [
    ("drive_type", sa.String(40)),
    ("body_class", sa.String(60)),
    ("fuel_type", sa.String(40)),
    ("engine", sa.String(60)),
    ("vin_decoded_at", sa.DateTime(timezone=True)),
]


def upgrade() -> None:
    with op.batch_alter_table("listings") as batch:
        for name, kind in COLUMNS:
            batch.add_column(sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("listings") as batch:
        for name, _ in reversed(COLUMNS):
            batch.drop_column(name)
