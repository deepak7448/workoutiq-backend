"""Personal data (BUILD_PLAN phase 5).

The person's onboarding answers, favourite exercises, food and water logs, body measurements and progress
photos (DATA_MODEL §1, §3, §8, §9). Custom routines live in `workout_plans` (kind `custom_routine`), which
gains the program routine a copy came from.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# `configuration` keys before and after this migration (written out: migrations never import app code).
OLD_CONFIG_KEYS = (
    "coach_enabled",
    "form_check_enabled",
    "maintenance_message",
    "min_app_version",
    "grievance_contact",
    "catalog_version",
    "client_names",
    "limits",
)
NEW_CONFIG_KEYS = (*OLD_CONFIG_KEYS, "image_sizes", "plans", "uploads")


def allow_config_keys(keys: tuple[str, ...]) -> None:
    op.drop_constraint(op.f("ck_configuration_key"), "configuration", type_="check")
    allowed = ", ".join(f"'{key}'" for key in keys)
    op.create_check_constraint("key", "configuration", f"key IN ({allowed})")


def upgrade() -> None:
    op.create_table(
        "body_measurements",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("measured_on", sa.Date(), nullable=False),
        sa.Column("weight_kg", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("chest_cm", sa.Numeric(precision=5, scale=1), nullable=True),
        sa.Column("waist_cm", sa.Numeric(precision=5, scale=1), nullable=True),
        sa.Column("arm_cm", sa.Numeric(precision=5, scale=1), nullable=True),
        sa.Column("thigh_cm", sa.Numeric(precision=5, scale=1), nullable=True),
        sa.Column("hip_cm", sa.Numeric(precision=5, scale=1), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("arm_cm BETWEEN 10 AND 300", name=op.f("ck_body_measurements_arm_cm")),
        sa.CheckConstraint("chest_cm BETWEEN 10 AND 300", name=op.f("ck_body_measurements_chest_cm")),
        sa.CheckConstraint("hip_cm BETWEEN 10 AND 300", name=op.f("ck_body_measurements_hip_cm")),
        sa.CheckConstraint(
            "num_nonnulls(weight_kg, chest_cm, waist_cm, arm_cm, thigh_cm, hip_cm) > 0",
            name=op.f("ck_body_measurements_at_least_one"),
        ),
        sa.CheckConstraint("thigh_cm BETWEEN 10 AND 300", name=op.f("ck_body_measurements_thigh_cm")),
        sa.CheckConstraint("waist_cm BETWEEN 10 AND 300", name=op.f("ck_body_measurements_waist_cm")),
        sa.CheckConstraint("weight_kg BETWEEN 20 AND 400", name=op.f("ck_body_measurements_weight_kg")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_body_measurements_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_body_measurements")),
        sa.UniqueConstraint("user_id", "measured_on", name=op.f("uq_body_measurements_user_id_measured_on")),
    )
    op.create_table(
        "progress_photos",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("taken_on", sa.Date(), nullable=False),
        sa.Column("object_key", sa.Text(), nullable=False),
        sa.Column("thumb_object_key", sa.Text(), nullable=False),
        sa.Column("width_px", sa.Integer(), nullable=False),
        sa.Column("height_px", sa.Integer(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_progress_photos_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_progress_photos")),
    )
    op.create_index(
        "ix_progress_photos_user_id_taken_on_id",
        "progress_photos",
        ["user_id", "taken_on", "id"],
        unique=False,
    )
    op.create_table(
        "user_goals",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("goal", sa.Text(), nullable=False),
        sa.Column("experience", sa.Text(), nullable=False),
        sa.Column("activity_level", sa.Text(), nullable=True),
        sa.Column("days_per_week", sa.SmallInteger(), nullable=False),
        sa.Column("workout_minutes", sa.SmallInteger(), nullable=False),
        sa.Column("equipment_preset", sa.Text(), nullable=False),
        sa.Column("equipment_ids", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("diet_type", sa.Text(), nullable=True),
        sa.Column("diet_modifiers", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "diet_modifiers <@ ARRAY['high_protein', 'budget_friendly']",
            name=op.f("ck_user_goals_diet_modifiers"),
        ),
        sa.CheckConstraint(
            "diet_type IN ('vegetarian', 'non_vegetarian', 'vegan')", name=op.f("ck_user_goals_diet_type")
        ),
        sa.CheckConstraint(
            "equipment_preset IN ('full_gym', 'home_dumbbells', 'bodyweight_only')",
            name=op.f("ck_user_goals_equipment_preset"),
        ),
        sa.CheckConstraint(
            "experience IN ('beginner', 'intermediate', 'advanced')", name=op.f("ck_user_goals_experience")
        ),
        sa.CheckConstraint(
            "goal IN ('muscle_building', 'fat_loss', 'strength', 'general_fitness', 'muscle_definition',"
            " 'weight_maintenance')",
            name=op.f("ck_user_goals_goal"),
        ),
        sa.CheckConstraint(
            "char_length(activity_level) <= 32", name=op.f("ck_user_goals_activity_level_length")
        ),
        sa.CheckConstraint("days_per_week BETWEEN 1 AND 7", name=op.f("ck_user_goals_days_per_week")),
        sa.CheckConstraint("workout_minutes BETWEEN 10 AND 240", name=op.f("ck_user_goals_workout_minutes")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_user_goals_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_user_goals")),
    )
    op.create_table(
        "water_logs",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("glass_ml", sa.SmallInteger(), nullable=False),
        sa.Column("glasses", sa.SmallInteger(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("glass_ml BETWEEN 50 AND 1000", name=op.f("ck_water_logs_glass_ml")),
        sa.CheckConstraint("glasses BETWEEN 0 AND 40", name=op.f("ck_water_logs_glasses")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_water_logs_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_water_logs")),
        sa.UniqueConstraint("user_id", "day", name=op.f("uq_water_logs_user_id_day")),
    )
    op.create_table(
        "favorite_exercises",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("exercise_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["exercise_id"],
            ["exercises.id"],
            name=op.f("fk_favorite_exercises_exercise_id_exercises"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_favorite_exercises_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", "exercise_id", name=op.f("pk_favorite_exercises")),
    )
    op.create_index(
        op.f("ix_favorite_exercises_exercise_id"), "favorite_exercises", ["exercise_id"], unique=False
    )
    op.create_table(
        "user_meals",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("client_id", sa.Text(), nullable=False),
        sa.Column("eaten_on", sa.Date(), nullable=False),
        sa.Column("meal", sa.Text(), nullable=False),
        sa.Column("food_id", sa.Uuid(), nullable=False),
        sa.Column("portion_id", sa.Uuid(), nullable=False),
        sa.Column("quantity", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("grams", sa.Numeric(precision=8, scale=2), nullable=False),
        sa.Column("kcal", sa.Numeric(precision=8, scale=2), nullable=False),
        sa.Column("protein_g", sa.Numeric(precision=8, scale=2), nullable=False),
        sa.Column("carbs_g", sa.Numeric(precision=8, scale=2), nullable=False),
        sa.Column("fat_g", sa.Numeric(precision=8, scale=2), nullable=False),
        sa.Column("logged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "meal IN ('breakfast', 'lunch', 'snack', 'dinner')", name=op.f("ck_user_meals_meal")
        ),
        sa.CheckConstraint("char_length(client_id) <= 64", name=op.f("ck_user_meals_client_id_length")),
        sa.CheckConstraint("grams > 0 AND grams <= 10000", name=op.f("ck_user_meals_grams")),
        sa.CheckConstraint(
            "kcal >= 0 AND protein_g >= 0 AND carbs_g >= 0 AND fat_g >= 0",
            name=op.f("ck_user_meals_not_negative"),
        ),
        sa.CheckConstraint("quantity > 0 AND quantity <= 1000", name=op.f("ck_user_meals_quantity")),
        sa.ForeignKeyConstraint(
            ["food_id"],
            ["nutrition_foods.id"],
            name=op.f("fk_user_meals_food_id_nutrition_foods"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["portion_id"],
            ["food_portions.id"],
            name=op.f("fk_user_meals_portion_id_food_portions"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_user_meals_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_meals")),
        sa.UniqueConstraint("user_id", "client_id", name=op.f("uq_user_meals_user_id_client_id")),
    )
    op.create_index(op.f("ix_user_meals_food_id"), "user_meals", ["food_id"], unique=False)
    op.create_index(op.f("ix_user_meals_portion_id"), "user_meals", ["portion_id"], unique=False)
    op.create_index("ix_user_meals_user_id_eaten_on", "user_meals", ["user_id", "eaten_on"], unique=False)
    op.add_column("workout_plans", sa.Column("source_routine_ref", sa.Text(), nullable=True))
    op.create_check_constraint(
        "source_routine_ref_length", "workout_plans", "char_length(source_routine_ref) <= 64"
    )
    op.add_column("workout_plans", sa.Column("tz_offset_min", sa.SmallInteger(), nullable=True))
    op.create_check_constraint("tz_offset_min", "workout_plans", "tz_offset_min BETWEEN -1080 AND 1080")
    # The shared upload pipeline (user rule 2026-12-10): pending -> ready | rejected, with a reason code.
    op.alter_column("media_uploads", "failure_key", new_column_name="reason")
    # A reason is now an ErrorCode (`file_too_large`), no longer a copy key (`errors.file_too_large`).
    op.execute("UPDATE media_uploads SET reason = substr(reason, 8) WHERE reason LIKE 'errors.%'")
    # No file names are taken or kept: only the bytes decide what a file is.
    op.drop_column("media_uploads", "declared_name")
    op.drop_constraint(op.f("ck_media_uploads_status"), "media_uploads", type_="check")
    op.execute("UPDATE media_uploads SET status = 'pending' WHERE status = 'checking'")
    op.execute("UPDATE media_uploads SET status = 'rejected' WHERE status = 'failed'")
    op.create_check_constraint(
        "status", "media_uploads", "status IN ('awaiting_upload', 'pending', 'ready', 'rejected', 'expired')"
    )
    # Photo sizes, the free plan's limits and the photo upload limits became admin settings (user decision
    # 2026-12-10, docs/CONFIGURATION.md). A saved `limits` row gets the new daily caps at their defaults (the
    # cache would otherwise log it as invalid and use the defaults anyway).
    allow_config_keys(NEW_CONFIG_KEYS)
    op.execute(
        "UPDATE configuration SET value = jsonb_set(jsonb_set(value, '{daily,new_meals}', '200'),"
        " '{daily,new_photos}', '20') WHERE key = 'limits' AND value ? 'daily'"
    )
    # onboarding.json keeps "prefer not to say" as the answer (contract review 2026-12-10).
    op.drop_constraint(op.f("ck_profiles_sex_for_formulas"), "profiles", type_="check")
    op.create_check_constraint(
        "sex_for_formulas", "profiles", "sex_for_formulas IN ('male', 'female', 'prefer_not_to_say')"
    )
    # Recovery is worked out on each read (user decision 2026-12-10): the cache table was never filled.
    op.drop_table("recovery_logs")


def downgrade() -> None:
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
    op.drop_constraint(op.f("ck_profiles_sex_for_formulas"), "profiles", type_="check")
    op.execute("UPDATE profiles SET sex_for_formulas = NULL WHERE sex_for_formulas = 'prefer_not_to_say'")
    op.create_check_constraint("sex_for_formulas", "profiles", "sex_for_formulas IN ('male', 'female')")
    op.execute("DELETE FROM configuration WHERE key IN ('image_sizes', 'plans', 'uploads')")
    allow_config_keys(OLD_CONFIG_KEYS)
    op.execute(
        "UPDATE configuration SET value = value #- '{daily,new_meals}' #- '{daily,new_photos}'"
        " WHERE key = 'limits'"
    )
    op.drop_constraint(op.f("ck_media_uploads_status"), "media_uploads", type_="check")
    op.execute("UPDATE media_uploads SET status = 'checking' WHERE status = 'pending'")
    op.execute("UPDATE media_uploads SET status = 'failed' WHERE status = 'rejected'")
    op.create_check_constraint(
        "status", "media_uploads", "status IN ('awaiting_upload', 'checking', 'ready', 'failed', 'expired')"
    )
    op.alter_column("media_uploads", "reason", new_column_name="failure_key")
    op.execute(
        "UPDATE media_uploads SET failure_key = 'errors.' || failure_key WHERE failure_key IS NOT NULL"
    )
    # The default only fills the rows already there; 0006's column had none.
    op.add_column("media_uploads", sa.Column("declared_name", sa.Text(), nullable=False, server_default=""))
    op.alter_column("media_uploads", "declared_name", server_default=None)
    op.drop_constraint(op.f("ck_workout_plans_tz_offset_min"), "workout_plans", type_="check")
    op.drop_column("workout_plans", "tz_offset_min")
    op.drop_constraint(op.f("ck_workout_plans_source_routine_ref_length"), "workout_plans", type_="check")
    op.drop_column("workout_plans", "source_routine_ref")
    op.drop_index("ix_user_meals_user_id_eaten_on", table_name="user_meals")
    op.drop_index(op.f("ix_user_meals_portion_id"), table_name="user_meals")
    op.drop_index(op.f("ix_user_meals_food_id"), table_name="user_meals")
    op.drop_table("user_meals")
    op.drop_index(op.f("ix_favorite_exercises_exercise_id"), table_name="favorite_exercises")
    op.drop_table("favorite_exercises")
    op.drop_table("water_logs")
    op.drop_table("user_goals")
    op.drop_index("ix_progress_photos_user_id_taken_on_id", table_name="progress_photos")
    op.drop_table("progress_photos")
    op.drop_table("body_measurements")
