"""Program routine ids stay reserved (BUILD_PLAN phase 9, parts 1-2 review round 2).

A routine removed in the admin (or dropped from the seed files) is archived instead of deleted, so its id
can't be taken by another routine later: logged workouts keep it as `routine_ref`. An archived routine has no
position in its program.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | Sequence[str] | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


TABLE = "workout_plan_routines"
CHECK = "ck_workout_plan_routines_position_if_live"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True))
    op.alter_column(TABLE, "position", existing_type=sa.SmallInteger(), nullable=True)
    op.create_check_constraint(op.f(CHECK), TABLE, "(archived_at IS NULL) = (position IS NOT NULL)")


def downgrade() -> None:
    """Archived routines come back visible, placed after their program's live routines."""
    op.drop_constraint(op.f(CHECK), TABLE, type_="check")
    op.execute(
        "UPDATE workout_plan_routines r SET position = placed.position FROM ("
        " SELECT id, (SELECT coalesce(max(live.position), -1) FROM workout_plan_routines live"
        "   WHERE live.plan_id = archived.plan_id AND live.archived_at IS NULL)"
        "  + row_number() OVER (PARTITION BY plan_id ORDER BY archived_at, key) AS position"
        " FROM workout_plan_routines archived WHERE archived_at IS NOT NULL) placed"
        " WHERE r.id = placed.id"
    )
    op.alter_column(TABLE, "position", existing_type=sa.SmallInteger(), nullable=False)
    op.drop_column(TABLE, "archived_at")
