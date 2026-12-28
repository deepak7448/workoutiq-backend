"""Supersets: an optional group number (1-50) on a custom routine's and a workout's exercises (2026-12-28).

Exercises of one routine or workout with the same number are one superset. Existing rows get NULL (no
superset), so old phones keep working.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("workout_plan_exercises", "workout_exercises")


def upgrade() -> None:
    for table in TABLES:
        op.add_column(table, sa.Column("superset", sa.SmallInteger(), nullable=True))
        op.create_check_constraint("superset_range", table, "superset BETWEEN 1 AND 50")


def downgrade() -> None:
    for table in TABLES:
        op.drop_column(table, "superset")  # its CHECK goes with it
