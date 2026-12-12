"""The orphan heart-rate sweep's index (BUILD_PLAN phase 11, security review L2).

Each night `purge_expired` removes `workout` heart-rate summaries 30 to 37 days old whose workout never
arrived (`orphan_workout_heart_rates`); this partial index on `created_at` lets it read just that week of
`workout` summaries instead of the whole table.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-12
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020"
down_revision: str | Sequence[str] | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

WORKOUT_ONLY = sa.text("subject_kind = 'workout'")


def upgrade() -> None:
    op.create_index(
        "ix_heart_rate_summaries_workout_created_at",
        "heart_rate_summaries",
        ["created_at"],
        postgresql_where=WORKOUT_ONLY,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_heart_rate_summaries_workout_created_at",
        table_name="heart_rate_summaries",
        postgresql_where=WORKOUT_ONLY,
    )
