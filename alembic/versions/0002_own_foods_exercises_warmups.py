"""Own foods and exercises, warm-up sets (2026-12-24).

`user_foods` and `user_exercises` (+ `user_exercise_muscles`) hold a person's own items. Workout blocks,
custom routine rows and records name a catalogue exercise or an own one (CHECK one_exercise); a food log entry
names a catalogue food and portion or an own food and its portion (CHECK one_food). `workout_sets.warmup`
marks a warm-up set, which History's `set_count` leaves out. The `own_items` configuration key is new.

Downgrade deletes what names an own item (its log entries, workout blocks with their sets, routine rows and
records) before it drops the tables: the older schema can't hold them.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-24 01:26:18.864557
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ONE_EXERCISE = "num_nonnulls(exercise_id, user_exercise_id) = 1"
ONE_FOOD = (
    "(food_id IS NOT NULL AND portion_id IS NOT NULL AND user_food_id IS NULL AND own_portion IS NULL)"
    " OR (food_id IS NULL AND portion_id IS NULL AND user_food_id IS NOT NULL AND own_portion IS NOT NULL)"
)
# A row naming an own item blocks deleting it, checked at commit: an account deletion cascades to both sides
# in one statement, in no set order, so a check at once (NO ACTION) can fire before the cascade removed it.
CHECKED_AT_COMMIT = {"deferrable": True, "initially": "DEFERRED"}
# Tables that name an exercise, and their foreign key's options; records are derived, so they go with it.
EXERCISE_USERS = {
    "workout_exercises": CHECKED_AT_COMMIT,
    "workout_plan_exercises": CHECKED_AT_COMMIT,
    "progress_records": {"ondelete": "CASCADE"},
}

CONFIG_KEYS = (
    "'coach_enabled', 'form_check_enabled', 'maintenance_message', 'min_app_version', "
    "'grievance_contact', 'catalog_version', 'client_names', 'limits', 'image_sizes', 'plans', "
    "'uploads', 'coach', 'sandbox_purchase_accounts', 'retention'"
)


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


def set_config_keys(keys: str) -> None:
    op.drop_constraint(op.f("ck_configuration_key"), "configuration", type_="check")
    op.create_check_constraint("key", "configuration", f"key IN ({keys})")


def upgrade() -> None:
    op.create_table(
        "user_exercises",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("client_uuid", sa.Uuid(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("equipment_id", sa.Uuid(), nullable=False),
        sa.Column("exercise_type", sa.Text(), nullable=False),
        sa.Column("unit", sa.Text(), nullable=False),
        sa.Column("favorited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "exercise_type IN ('compound', 'isolation', 'stretching', 'cardio')",
            name=op.f("ck_user_exercises_exercise_type"),
        ),
        sa.CheckConstraint("unit IN ('reps', 'time')", name=op.f("ck_user_exercises_unit")),
        sa.CheckConstraint("char_length(name) <= 80", name=op.f("ck_user_exercises_name_length")),
        sa.ForeignKeyConstraint(
            ["equipment_id"],
            ["equipment.id"],
            name=op.f("fk_user_exercises_equipment_id_equipment"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_user_exercises_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_exercises")),
        sa.UniqueConstraint("user_id", "client_uuid", name=op.f("uq_user_exercises_user_id_client_uuid")),
    )
    op.create_index(
        "ix_user_exercises_deleted_at",
        "user_exercises",
        ["deleted_at"],
        postgresql_where=sa.text("deleted_at IS NOT NULL"),
    )
    op.create_index(op.f("ix_user_exercises_equipment_id"), "user_exercises", ["equipment_id"])
    op.create_table(
        "user_exercise_muscles",
        sa.Column("user_exercise_id", sa.Uuid(), nullable=False),
        sa.Column("muscle_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.CheckConstraint("role IN ('primary', 'secondary')", name=op.f("ck_user_exercise_muscles_role")),
        sa.ForeignKeyConstraint(
            ["muscle_id"],
            ["anatomical_muscles.id"],
            name=op.f("fk_user_exercise_muscles_muscle_id_anatomical_muscles"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_exercise_id"],
            ["user_exercises.id"],
            name=op.f("fk_user_exercise_muscles_user_exercise_id_user_exercises"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_exercise_id", "muscle_id", name=op.f("pk_user_exercise_muscles")),
    )
    op.create_index(op.f("ix_user_exercise_muscles_muscle_id"), "user_exercise_muscles", ["muscle_id"])
    op.create_table(
        "user_foods",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("client_uuid", sa.Uuid(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kcal_100g", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("protein_g_100g", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("carbs_g_100g", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("fat_g_100g", sa.Numeric(precision=5, scale=2), nullable=False),
        sa.Column("serving_label", sa.Text(), nullable=True),
        sa.Column("serving_grams", sa.Numeric(precision=6, scale=2), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "(serving_label IS NULL) = (serving_grams IS NULL)", name=op.f("ck_user_foods_serving_complete")
        ),
        sa.CheckConstraint("char_length(name) <= 80", name=op.f("ck_user_foods_name_length")),
        sa.CheckConstraint(
            "char_length(serving_label) <= 40", name=op.f("ck_user_foods_serving_label_length")
        ),
        sa.CheckConstraint("kcal_100g BETWEEN 0 AND 900", name=op.f("ck_user_foods_kcal_100g")),
        sa.CheckConstraint(
            "protein_g_100g BETWEEN 0 AND 100 AND carbs_g_100g BETWEEN 0 AND 100"
            " AND fat_g_100g BETWEEN 0 AND 100",
            name=op.f("ck_user_foods_macros_100g"),
        ),
        sa.CheckConstraint(
            "serving_grams > 0 AND serving_grams <= 2000", name=op.f("ck_user_foods_serving_grams")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_user_foods_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_foods")),
        sa.UniqueConstraint("user_id", "client_uuid", name=op.f("uq_user_foods_user_id_client_uuid")),
    )
    op.create_index(
        "ix_user_foods_deleted_at",
        "user_foods",
        ["deleted_at"],
        postgresql_where=sa.text("deleted_at IS NOT NULL"),
    )

    for table, fk_options in EXERCISE_USERS.items():
        op.add_column(table, sa.Column("user_exercise_id", sa.Uuid(), nullable=True))
        op.alter_column(table, "exercise_id", existing_type=sa.Uuid(), nullable=True)
        op.create_index(op.f(f"ix_{table}_user_exercise_id"), table, ["user_exercise_id"])
        op.create_foreign_key(
            op.f(f"fk_{table}_user_exercise_id_user_exercises"),
            table,
            "user_exercises",
            ["user_exercise_id"],
            ["id"],
            **fk_options,
        )
        op.create_check_constraint("one_exercise", table, ONE_EXERCISE)
    op.create_unique_constraint(
        op.f("uq_progress_records_user_id_user_exercise_id_record_type"),
        "progress_records",
        ["user_id", "user_exercise_id", "record_type"],
    )

    op.add_column("user_meals", sa.Column("user_food_id", sa.Uuid(), nullable=True))
    op.add_column("user_meals", sa.Column("own_portion", sa.Text(), nullable=True))
    op.alter_column("user_meals", "food_id", existing_type=sa.Uuid(), nullable=True)
    op.alter_column("user_meals", "portion_id", existing_type=sa.Uuid(), nullable=True)
    op.create_index(op.f("ix_user_meals_user_food_id"), "user_meals", ["user_food_id"])
    op.create_foreign_key(
        op.f("fk_user_meals_user_food_id_user_foods"),
        "user_meals",
        "user_foods",
        ["user_food_id"],
        ["id"],
        **CHECKED_AT_COMMIT,
    )
    op.create_check_constraint("one_food", "user_meals", ONE_FOOD)
    op.create_check_constraint("own_portion", "user_meals", "own_portion IN ('g', 'serving')")

    op.add_column("workout_sets", sa.Column("warmup", sa.Boolean(), server_default="false", nullable=False))
    op.execute(workout_history("s.done AND NOT s.warmup"))
    set_config_keys(f"{CONFIG_KEYS}, 'own_items'")


def downgrade() -> None:
    op.execute("DELETE FROM configuration WHERE key = 'own_items'")
    set_config_keys(CONFIG_KEYS)
    op.execute(workout_history("s.done"))
    op.drop_column("workout_sets", "warmup")

    op.execute("DELETE FROM user_meals WHERE user_food_id IS NOT NULL")
    op.drop_constraint(op.f("ck_user_meals_own_portion"), "user_meals", type_="check")
    op.drop_constraint(op.f("ck_user_meals_one_food"), "user_meals", type_="check")
    op.drop_column("user_meals", "own_portion")
    op.drop_column("user_meals", "user_food_id")  # its index and foreign key go with it
    op.alter_column("user_meals", "portion_id", existing_type=sa.Uuid(), nullable=False)
    op.alter_column("user_meals", "food_id", existing_type=sa.Uuid(), nullable=False)

    op.drop_constraint(
        op.f("uq_progress_records_user_id_user_exercise_id_record_type"), "progress_records", type_="unique"
    )
    for table in EXERCISE_USERS:
        # A workout block's sets go with it (cascade).
        op.execute(f"DELETE FROM {table} WHERE user_exercise_id IS NOT NULL")  # noqa: S608 (constant names)
        op.drop_constraint(op.f(f"ck_{table}_one_exercise"), table, type_="check")
        op.drop_column(table, "user_exercise_id")
        op.alter_column(table, "exercise_id", existing_type=sa.Uuid(), nullable=False)

    op.drop_table("user_foods")
    op.drop_table("user_exercise_muscles")
    op.drop_table("user_exercises")
