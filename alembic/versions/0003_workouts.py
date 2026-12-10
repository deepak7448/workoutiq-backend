"""Workouts sync (BUILD_PLAN phase 3).

The phone's finished workouts with their exercises and sets, personal records, the recovery cache, and the
`workout_history` view (DATA_MODEL §4, §10). Phase 4a adds imported workouts to the view.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# One place to page through History. set_count counts done sets, as the phone's History does.
WORKOUT_HISTORY = """
CREATE VIEW workout_history AS
SELECT w.id, w.user_id, w.client_uuid, 'app'::text AS source, w.name, w.started_at, w.tz_offset_min,
       w.duration_s,
       (SELECT count(*) FROM workout_exercises e WHERE e.user_workout_id = w.id)::int AS exercise_count,
       (SELECT count(*) FROM workout_sets s WHERE s.user_workout_id = w.id AND s.done)::int AS set_count
FROM user_workouts w
"""


def upgrade() -> None:
    op.create_table(
        "user_workouts",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("client_uuid", sa.Uuid(), nullable=False),
        sa.Column("local_id", sa.Text(), nullable=True),
        sa.Column("routine_ref", sa.Text(), nullable=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("tz_offset_min", sa.SmallInteger(), nullable=False),
        sa.Column("duration_s", sa.Integer(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("char_length(local_id) <= 64", name=op.f("ck_user_workouts_local_id_length")),
        sa.CheckConstraint("char_length(name) <= 80", name=op.f("ck_user_workouts_name_length")),
        sa.CheckConstraint("char_length(notes) <= 2000", name=op.f("ck_user_workouts_notes_length")),
        sa.CheckConstraint(
            "char_length(routine_ref) <= 64", name=op.f("ck_user_workouts_routine_ref_length")
        ),
        sa.CheckConstraint("duration_s BETWEEN 1 AND 86400", name=op.f("ck_user_workouts_duration_s")),
        sa.CheckConstraint(
            "tz_offset_min BETWEEN -1080 AND 1080", name=op.f("ck_user_workouts_tz_offset_min")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_user_workouts_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_workouts")),
        sa.UniqueConstraint("user_id", "client_uuid", name=op.f("uq_user_workouts_user_id_client_uuid")),
    )
    op.create_index(
        "ix_user_workouts_user_id_started_at_id",
        "user_workouts",
        ["user_id", "started_at", "id"],
        unique=False,
    )
    op.create_table(
        "recovery_logs",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("muscle_id", sa.Uuid(), nullable=False),
        sa.Column("last_trained_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("load_72h", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["muscle_id"],
            ["anatomical_muscles.id"],
            name=op.f("fk_recovery_logs_muscle_id_anatomical_muscles"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_recovery_logs_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", "muscle_id", name=op.f("pk_recovery_logs")),
    )
    op.create_table(
        "workout_exercises",
        sa.Column("user_workout_id", sa.Uuid(), nullable=False),
        sa.Column("exercise_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["exercise_id"],
            ["exercises.id"],
            name=op.f("fk_workout_exercises_exercise_id_exercises"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_workout_id"],
            ["user_workouts.id"],
            name=op.f("fk_workout_exercises_user_workout_id_user_workouts"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workout_exercises")),
        sa.UniqueConstraint(
            "user_workout_id", "position", name=op.f("uq_workout_exercises_user_workout_id_position")
        ),
    )
    op.create_index(
        op.f("ix_workout_exercises_exercise_id"), "workout_exercises", ["exercise_id"], unique=False
    )
    op.create_table(
        "workout_sets",
        sa.Column("user_workout_id", sa.Uuid(), nullable=False),
        sa.Column("workout_exercise_id", sa.Uuid(), nullable=False),
        sa.Column("client_uuid", sa.Uuid(), nullable=True),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("kg", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("reps", sa.Integer(), nullable=True),
        sa.Column("done", sa.Boolean(), nullable=False),
        sa.Column("method", sa.Text(), server_default="manual", nullable=False),
        sa.Column("confidence", sa.Numeric(precision=4, scale=3), nullable=True),
        sa.Column("corrected", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("auto_reps", sa.Integer(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "method IN ('manual', 'camera', 'imu', 'watch', 'fused')", name=op.f("ck_workout_sets_method")
        ),
        sa.CheckConstraint("auto_reps BETWEEN 0 AND 3600", name=op.f("ck_workout_sets_auto_reps")),
        sa.CheckConstraint(
            "client_uuid IS NOT NULL OR NOT done", name=op.f("ck_workout_sets_done_has_client_uuid")
        ),
        sa.CheckConstraint("confidence BETWEEN 0 AND 1", name=op.f("ck_workout_sets_confidence")),
        sa.CheckConstraint("done = (reps IS NOT NULL)", name=op.f("ck_workout_sets_reps_when_done")),
        sa.CheckConstraint("kg BETWEEN 0 AND 1000", name=op.f("ck_workout_sets_kg")),
        sa.CheckConstraint("reps BETWEEN 0 AND 3600", name=op.f("ck_workout_sets_reps")),
        sa.ForeignKeyConstraint(
            ["user_workout_id"],
            ["user_workouts.id"],
            name=op.f("fk_workout_sets_user_workout_id_user_workouts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["workout_exercise_id"],
            ["workout_exercises.id"],
            name=op.f("fk_workout_sets_workout_exercise_id_workout_exercises"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workout_sets")),
        sa.UniqueConstraint(
            "user_workout_id", "client_uuid", name=op.f("uq_workout_sets_user_workout_id_client_uuid")
        ),
    )
    op.create_index(
        "ix_workout_sets_workout_exercise_id_position",
        "workout_sets",
        ["workout_exercise_id", "position"],
        unique=False,
    )
    op.create_table(
        "progress_records",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("exercise_id", sa.Uuid(), nullable=False),
        sa.Column("record_type", sa.Text(), nullable=False),
        sa.Column("value", sa.Numeric(precision=7, scale=2), nullable=False),
        sa.Column("kg", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("reps", sa.Integer(), nullable=False),
        sa.Column("workout_set_id", sa.Uuid(), nullable=False),
        sa.Column("achieved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "record_type IN ('heaviest_set', 'best_e1rm', 'most_reps_bodyweight')",
            name=op.f("ck_progress_records_record_type"),
        ),
        sa.ForeignKeyConstraint(
            ["exercise_id"],
            ["exercises.id"],
            name=op.f("fk_progress_records_exercise_id_exercises"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_progress_records_user_id_users"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["workout_set_id"],
            ["workout_sets.id"],
            name=op.f("fk_progress_records_workout_set_id_workout_sets"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_progress_records")),
        sa.UniqueConstraint(
            "user_id",
            "exercise_id",
            "record_type",
            name=op.f("uq_progress_records_user_id_exercise_id_record_type"),
        ),
    )
    op.create_index(
        op.f("ix_progress_records_workout_set_id"), "progress_records", ["workout_set_id"], unique=False
    )
    op.create_index(
        op.f("ix_progress_records_exercise_id"), "progress_records", ["exercise_id"], unique=False
    )
    op.execute(WORKOUT_HISTORY)


def downgrade() -> None:
    op.execute("DROP VIEW workout_history")
    op.drop_index(op.f("ix_progress_records_exercise_id"), table_name="progress_records")
    op.drop_index(op.f("ix_progress_records_workout_set_id"), table_name="progress_records")
    op.drop_table("progress_records")
    op.drop_index("ix_workout_sets_workout_exercise_id_position", table_name="workout_sets")
    op.drop_table("workout_sets")
    op.drop_index(op.f("ix_workout_exercises_exercise_id"), table_name="workout_exercises")
    op.drop_table("workout_exercises")
    op.drop_table("recovery_logs")
    op.drop_index("ix_user_workouts_user_id_started_at_id", table_name="user_workouts")
    op.drop_table("user_workouts")
