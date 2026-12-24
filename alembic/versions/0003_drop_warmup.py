"""Drop warm-up sets (user, 2026-12-24).

Warm-up sets were removed: every done set counts again. History's `set_count` goes back to migration 0001's
filter before `workout_sets.warmup` is dropped (the view uses the column). Downgrade re-adds the column as
false for every set, so no set is a warm-up after it.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-24 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def workout_history(done_sets: str) -> str:
    """Migration 0001's view with History's set count filter."""
    # Only this file's constants go in.
    return f"""
CREATE OR REPLACE VIEW workout_history AS
SELECT w.id, w.user_id, w.client_uuid, 'app'::text AS source, w.name, w.started_at, w.tz_offset_min,
       w.duration_s,
       (SELECT count(*) FROM workout_exercises e WHERE e.user_workout_id = w.id)::int AS exercise_count,
       (SELECT count(*) FROM workout_sets s WHERE s.user_workout_id = w.id AND {done_sets})::int AS set_count
FROM user_workouts w
UNION ALL
SELECT i.id, i.user_id, NULL::uuid, 'imported'::text, i.type, i.started_at, i.tz_offset_min, i.duration_s,
       0, 0
FROM imported_workouts i
WHERE i.duplicate_choice = 'keep_both'
   OR (i.duplicate_choice IS NULL AND i.overlaps_workout_client_uuid IS NULL)
"""  # noqa: S608


def upgrade() -> None:
    op.execute(workout_history("s.done"))
    op.drop_column("workout_sets", "warmup")


def downgrade() -> None:
    op.add_column("workout_sets", sa.Column("warmup", sa.Boolean(), server_default="false", nullable=False))
    op.execute(workout_history("s.done AND NOT s.warmup"))
