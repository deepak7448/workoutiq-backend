"""Subscriptions, fix round 2 (BUILD_PLAN phase 8): a partial index for the hourly lapse sweep
(repo.expire_lapsed), so it reads only rows that still say they give access, not every ended one.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | Sequence[str] | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_subscriptions_lapse_sweep",
        "subscriptions",
        ["store", "current_period_end"],
        unique=False,
        postgresql_where=sa.text("status IN ('active', 'in_grace', 'cancelled')"),
    )


def downgrade() -> None:
    op.drop_index("ix_subscriptions_lapse_sweep", table_name="subscriptions")
