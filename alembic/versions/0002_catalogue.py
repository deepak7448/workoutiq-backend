"""Catalogue (BUILD_PLAN phase 2).

Muscles, groups, equipment, workout categories, exercises with their muscles, equipment and media slots, media
files and uploads, 3D model manifests, programs, foods and meal plans, store products, featured items, and the
profiles.active_plan_id foreign key (DATA_MODEL §2, §3, §8, §13, §14).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "anatomy_bodies",
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("last_version", sa.Integer(), nullable=False),
        sa.CheckConstraint("body IN ('male', 'female')", name=op.f("ck_anatomy_bodies_body")),
        sa.PrimaryKeyConstraint("body", name=op.f("pk_anatomy_bodies")),
    )
    op.create_table(
        "equipment",
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("i18n", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.CheckConstraint("key ~ '^[a-z0-9_]+$'", name=op.f("ck_equipment_key_format")),
        sa.CheckConstraint("char_length(display_name) <= 60", name=op.f("ck_equipment_display_name_length")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_equipment")),
        sa.UniqueConstraint("key", name=op.f("uq_equipment_key")),
    )
    op.create_table(
        "featured_items",
        sa.Column("slot", sa.Text(), nullable=False),
        sa.Column("item_key", sa.Text(), nullable=False),
        sa.Column("start_on", sa.Date(), nullable=False),
        sa.Column("end_on", sa.Date(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        postgresql.ExcludeConstraint(
            (sa.column("slot"), "="),
            (sa.text("daterange(start_on, end_on, '[]')"), "&&"),
            using="gist",
            name="featured_items_no_overlap",
        ),
        sa.CheckConstraint(
            "slot IN ('home_program', 'explore_exercise', 'nutrition_food')",
            name=op.f("ck_featured_items_slot"),
        ),
        sa.CheckConstraint("end_on >= start_on", name=op.f("ck_featured_items_dates")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_featured_items")),
    )
    op.create_table(
        "meal_plans",
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("diet_type", sa.Text(), nullable=False),
        sa.Column("modifiers", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("sample", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("i18n", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.CheckConstraint("key ~ '^[a-z0-9_]+$'", name=op.f("ck_meal_plans_key_format")),
        sa.CheckConstraint("char_length(name) <= 80", name=op.f("ck_meal_plans_name_length")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_meal_plans")),
        sa.UniqueConstraint("key", name=op.f("uq_meal_plans_key")),
    )
    op.create_table(
        "muscle_groups",
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("group_word", sa.Text(), nullable=False),
        sa.Column("sort_order", sa.SmallInteger(), nullable=False),
        sa.Column("custom", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("i18n", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.CheckConstraint("key ~ '^[a-z0-9_]+$'", name=op.f("ck_muscle_groups_key_format")),
        sa.CheckConstraint(
            "char_length(display_name) <= 60", name=op.f("ck_muscle_groups_display_name_length")
        ),
        sa.CheckConstraint("char_length(group_word) <= 40", name=op.f("ck_muscle_groups_group_word_length")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_muscle_groups")),
        sa.UniqueConstraint("display_name", name=op.f("uq_muscle_groups_display_name")),
        sa.UniqueConstraint("key", name=op.f("uq_muscle_groups_key")),
    )
    op.create_table(
        "nutrition_foods",
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("hindi_name", sa.Text(), nullable=True),
        sa.Column("diet_tags", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("kcal_100g", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("protein_g_100g", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("carbs_g_100g", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("fat_g_100g", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("estimate", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("flag", sa.Text(), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("i18n", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.CheckConstraint(
            "diet_tags <@ ARRAY['veg', 'vegan', 'egg', 'non_veg']", name=op.f("ck_nutrition_foods_diet_tags")
        ),
        sa.CheckConstraint("key ~ '^[a-z0-9_]+$'", name=op.f("ck_nutrition_foods_key_format")),
        sa.CheckConstraint(
            "char_length(display_name) <= 80", name=op.f("ck_nutrition_foods_display_name_length")
        ),
        sa.CheckConstraint(
            "char_length(hindi_name) <= 80", name=op.f("ck_nutrition_foods_hindi_name_length")
        ),
        sa.CheckConstraint("char_length(source) <= 600", name=op.f("ck_nutrition_foods_source_length")),
        sa.CheckConstraint(
            "kcal_100g >= 0 AND protein_g_100g >= 0 AND carbs_g_100g >= 0 AND fat_g_100g >= 0",
            name=op.f("ck_nutrition_foods_per_100g_not_negative"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_nutrition_foods")),
        sa.UniqueConstraint("key", name=op.f("uq_nutrition_foods_key")),
    )
    op.create_index(
        "ix_nutrition_foods_display_name_trgm",
        "nutrition_foods",
        ["display_name"],
        unique=False,
        postgresql_using="gin",
        postgresql_ops={"display_name": "gin_trgm_ops"},
    )
    op.create_index(
        "ix_nutrition_foods_hindi_name_trgm",
        "nutrition_foods",
        ["hindi_name"],
        unique=False,
        postgresql_using="gin",
        postgresql_ops={"hindi_name": "gin_trgm_ops"},
    )
    op.create_table(
        "subscription_products",
        sa.Column("plan", sa.Text(), nullable=False),
        sa.Column("period", sa.Text(), nullable=False),
        sa.Column("play_product_id", sa.Text(), nullable=True),
        sa.Column("app_store_product_id", sa.Text(), nullable=True),
        sa.Column("example_amount_inr", sa.Integer(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.CheckConstraint("key ~ '^[a-z0-9_]+$'", name=op.f("ck_subscription_products_key_format")),
        sa.CheckConstraint("period IN ('month', 'year')", name=op.f("ck_subscription_products_period")),
        sa.CheckConstraint("plan IN ('premium')", name=op.f("ck_subscription_products_plan")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_subscription_products")),
        sa.UniqueConstraint("key", name=op.f("uq_subscription_products_key")),
    )
    op.create_table(
        "workout_categories",
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("level", sa.Text(), nullable=False),
        sa.Column("days_per_week", sa.SmallInteger(), nullable=False),
        sa.Column("equipment_note", sa.Text(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("i18n", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.CheckConstraint("key ~ '^[a-z0-9_]+$'", name=op.f("ck_workout_categories_key_format")),
        sa.CheckConstraint(
            "char_length(description) <= 300", name=op.f("ck_workout_categories_description_length")
        ),
        sa.CheckConstraint(
            "char_length(equipment_note) <= 200", name=op.f("ck_workout_categories_equipment_note_length")
        ),
        sa.CheckConstraint("char_length(name) <= 60", name=op.f("ck_workout_categories_name_length")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workout_categories")),
        sa.UniqueConstraint("key", name=op.f("uq_workout_categories_key")),
    )
    op.create_table(
        "anatomical_muscles",
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("common_name", sa.Text(), nullable=False),
        sa.Column("group_id", sa.Uuid(), nullable=False),
        sa.Column("location", sa.Text(), nullable=False),
        sa.Column("primary_function", sa.Text(), nullable=False),
        sa.Column("secondary_function", sa.Text(), nullable=True),
        sa.Column("layer", sa.Text(), nullable=False),
        sa.Column("views", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("i18n", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.CheckConstraint("key ~ '^[a-z0-9_]+$'", name=op.f("ck_anatomical_muscles_key_format")),
        sa.CheckConstraint("layer IN ('superficial', 'deep')", name=op.f("ck_anatomical_muscles_layer")),
        sa.CheckConstraint(
            "views <@ ARRAY['front', 'back', 'left', 'right']", name=op.f("ck_anatomical_muscles_views")
        ),
        sa.CheckConstraint(
            "char_length(common_name) <= 120", name=op.f("ck_anatomical_muscles_common_name_length")
        ),
        sa.CheckConstraint(
            "char_length(display_name) <= 120", name=op.f("ck_anatomical_muscles_display_name_length")
        ),
        sa.CheckConstraint(
            "char_length(location) <= 600", name=op.f("ck_anatomical_muscles_location_length")
        ),
        sa.CheckConstraint(
            "char_length(primary_function) <= 600", name=op.f("ck_anatomical_muscles_primary_function_length")
        ),
        sa.CheckConstraint(
            "char_length(secondary_function) <= 600",
            name=op.f("ck_anatomical_muscles_secondary_function_length"),
        ),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["muscle_groups.id"],
            name=op.f("fk_anatomical_muscles_group_id_muscle_groups"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_anatomical_muscles")),
        sa.UniqueConstraint("key", name=op.f("uq_anatomical_muscles_key")),
    )
    op.create_index(op.f("ix_anatomical_muscles_group_id"), "anatomical_muscles", ["group_id"], unique=False)
    op.create_table(
        "anatomy_models",
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("placeholder", sa.Boolean(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("format", sa.Text(), nullable=False),
        sa.Column("format_note", sa.Text(), nullable=True),
        sa.Column("glb_file_id", sa.Uuid(), nullable=True),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("generator", sa.Text(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("uploaded_by", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.CheckConstraint("key ~ '^[a-z0-9_]+$'", name=op.f("ck_anatomy_models_key_format")),
        sa.CheckConstraint(
            "status IN ('current', 'draft', 'previous', 'rolled_back')", name=op.f("ck_anatomy_models_status")
        ),
        sa.CheckConstraint(
            "char_length(display_name) <= 120", name=op.f("ck_anatomy_models_display_name_length")
        ),
        sa.ForeignKeyConstraint(
            ["body"], ["anatomy_bodies.body"], name=op.f("fk_anatomy_models_body_anatomy_bodies")
        ),
        sa.ForeignKeyConstraint(
            ["uploaded_by"],
            ["users.id"],
            name=op.f("fk_anatomy_models_uploaded_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_anatomy_models")),
        sa.UniqueConstraint("body", "version", name=op.f("uq_anatomy_models_body_version")),
        sa.UniqueConstraint("key", name=op.f("uq_anatomy_models_key")),
    )
    op.create_index(
        "uq_anatomy_models_body_current",
        "anatomy_models",
        ["body"],
        unique=True,
        postgresql_where=sa.text("status = 'current'"),
    )
    op.create_index(
        "uq_anatomy_models_body_draft",
        "anatomy_models",
        ["body"],
        unique=True,
        postgresql_where=sa.text("status = 'draft'"),
    )
    op.create_table(
        "exercises",
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("difficulty", sa.Text(), nullable=False),
        sa.Column("exercise_type", sa.Text(), nullable=False),
        sa.Column("equipment_match", sa.Text(), nullable=False),
        sa.Column("unlisted_equipment", sa.Text(), nullable=True),
        sa.Column("starting_position", sa.Text(), nullable=False),
        sa.Column("breathing", sa.Text(), nullable=False),
        sa.Column("movement_steps", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("common_mistakes", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("safety", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("recommended_sets", sa.Text(), nullable=False),
        sa.Column("recommended_reps", sa.Text(), nullable=False),
        sa.Column("recommended_rest", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="draft", nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("i18n", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.CheckConstraint(
            "difficulty IN ('beginner', 'intermediate', 'advanced')", name=op.f("ck_exercises_difficulty")
        ),
        sa.CheckConstraint("equipment_match IN ('all', 'any')", name=op.f("ck_exercises_equipment_match")),
        sa.CheckConstraint(
            "exercise_type IN ('compound', 'isolation')", name=op.f("ck_exercises_exercise_type")
        ),
        sa.CheckConstraint("key ~ '^[a-z0-9_]+$'", name=op.f("ck_exercises_key_format")),
        sa.CheckConstraint("status IN ('draft', 'published')", name=op.f("ck_exercises_status")),
        sa.CheckConstraint("char_length(breathing) <= 600", name=op.f("ck_exercises_breathing_length")),
        sa.CheckConstraint("char_length(description) <= 600", name=op.f("ck_exercises_description_length")),
        sa.CheckConstraint("char_length(name) <= 80", name=op.f("ck_exercises_name_length")),
        sa.CheckConstraint(
            "char_length(recommended_reps) <= 40", name=op.f("ck_exercises_recommended_reps_length")
        ),
        sa.CheckConstraint(
            "char_length(recommended_rest) <= 40", name=op.f("ck_exercises_recommended_rest_length")
        ),
        sa.CheckConstraint(
            "char_length(recommended_sets) <= 40", name=op.f("ck_exercises_recommended_sets_length")
        ),
        sa.CheckConstraint(
            "char_length(starting_position) <= 600", name=op.f("ck_exercises_starting_position_length")
        ),
        sa.CheckConstraint(
            "char_length(unlisted_equipment) <= 120", name=op.f("ck_exercises_unlisted_equipment_length")
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"], ["users.id"], name=op.f("fk_exercises_updated_by_users"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_exercises")),
        sa.UniqueConstraint("key", name=op.f("uq_exercises_key")),
        sa.UniqueConstraint("slug", name=op.f("uq_exercises_slug")),
    )
    op.create_index(op.f("ix_exercises_difficulty"), "exercises", ["difficulty"], unique=False)
    op.create_index(
        "ix_exercises_name_trgm",
        "exercises",
        ["name"],
        unique=False,
        postgresql_using="gin",
        postgresql_ops={"name": "gin_trgm_ops"},
    )
    op.create_index("ix_exercises_status_category", "exercises", ["status", "category"], unique=False)
    op.create_table(
        "food_portions",
        sa.Column("food_id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("grams", sa.Numeric(precision=7, scale=2), nullable=False),
        sa.Column("approx", sa.Boolean(), nullable=False),
        sa.Column("basis", sa.Text(), nullable=False),
        sa.Column("flag", sa.Text(), nullable=True),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("i18n", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.CheckConstraint("char_length(label) <= 80", name=op.f("ck_food_portions_label_length")),
        sa.CheckConstraint("grams > 0", name=op.f("ck_food_portions_grams_positive")),
        sa.ForeignKeyConstraint(
            ["food_id"],
            ["nutrition_foods.id"],
            name=op.f("fk_food_portions_food_id_nutrition_foods"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_food_portions")),
        sa.UniqueConstraint("food_id", "key", name=op.f("uq_food_portions_food_id_key")),
    )
    op.create_table(
        "media_uploads",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("target_ref", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("declared_name", sa.Text(), nullable=False),
        sa.Column("declared_type", sa.Text(), nullable=False),
        sa.Column("declared_size", sa.BigInteger(), nullable=False),
        sa.Column("staging_key", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("failure_key", sa.Text(), nullable=True),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "purpose IN ('exercise_image', 'exercise_video', 'anatomy_glb', 'progress_photo', "
            "'profile_photo')",
            name=op.f("ck_media_uploads_purpose"),
        ),
        sa.CheckConstraint(
            "status IN ('awaiting_upload', 'checking', 'ready', 'failed', 'expired')",
            name=op.f("ck_media_uploads_status"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_media_uploads_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_media_uploads")),
    )
    op.create_index(
        "ix_media_uploads_status_expires_at", "media_uploads", ["status", "expires_at"], unique=False
    )
    op.create_index(op.f("ix_media_uploads_user_id"), "media_uploads", ["user_id"], unique=False)
    op.create_table(
        "workout_plans",
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=True),
        sa.Column("owner_user_id", sa.Uuid(), nullable=True),
        sa.Column("client_id", sa.Text(), nullable=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("category_id", sa.Uuid(), nullable=True),
        sa.Column("level", sa.Text(), nullable=True),
        sa.Column("weeks", sa.SmallInteger(), nullable=True),
        sa.Column("days_per_week", sa.SmallInteger(), nullable=True),
        sa.Column("access", sa.Text(), server_default="free", nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), server_default="draft", nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("i18n", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.CheckConstraint("access IN ('free', 'premium')", name=op.f("ck_workout_plans_access")),
        sa.CheckConstraint("key ~ '^[a-z0-9_]+$'", name=op.f("ck_workout_plans_key_format")),
        sa.CheckConstraint(
            "kind <> 'custom_routine' OR (owner_user_id IS NOT NULL AND client_id IS NOT NULL)",
            name=op.f("ck_workout_plans_routine_has_owner"),
        ),
        sa.CheckConstraint(
            "kind <> 'program' OR (owner_user_id IS NULL AND key IS NOT NULL AND category_id IS NOT NULL"
            " AND level IS NOT NULL AND days_per_week IS NOT NULL AND description IS NOT NULL)",
            name=op.f("ck_workout_plans_program_is_complete"),
        ),
        sa.CheckConstraint("kind IN ('program', 'custom_routine')", name=op.f("ck_workout_plans_kind")),
        sa.CheckConstraint("status IN ('draft', 'published')", name=op.f("ck_workout_plans_status")),
        sa.CheckConstraint("char_length(client_id) <= 64", name=op.f("ck_workout_plans_client_id_length")),
        sa.CheckConstraint(
            "char_length(description) <= 600", name=op.f("ck_workout_plans_description_length")
        ),
        sa.CheckConstraint("char_length(name) <= 80", name=op.f("ck_workout_plans_name_length")),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["workout_categories.id"],
            name=op.f("fk_workout_plans_category_id_workout_categories"),
        ),
        sa.ForeignKeyConstraint(
            ["owner_user_id"],
            ["users.id"],
            name=op.f("fk_workout_plans_owner_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workout_plans")),
        sa.UniqueConstraint("key", name=op.f("uq_workout_plans_key")),
    )
    op.create_index("ix_workout_plans_kind_status", "workout_plans", ["kind", "status"], unique=False)
    op.create_index(
        "uq_workout_plans_owner_user_id_client_id",
        "workout_plans",
        ["owner_user_id", "client_id"],
        unique=True,
        postgresql_where=sa.text("owner_user_id IS NOT NULL"),
    )
    op.create_table(
        "anatomy_meshes",
        sa.Column("model_id", sa.Uuid(), nullable=False),
        sa.Column("mesh_name", sa.Text(), nullable=False),
        sa.Column("side", sa.Text(), nullable=True),
        sa.Column("layer", sa.Text(), nullable=True),
        sa.Column("category", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("side IN ('left', 'right')", name=op.f("ck_anatomy_meshes_side")),
        sa.CheckConstraint("char_length(mesh_name) <= 120", name=op.f("ck_anatomy_meshes_mesh_name_length")),
        sa.ForeignKeyConstraint(
            ["model_id"],
            ["anatomy_models.id"],
            name=op.f("fk_anatomy_meshes_model_id_anatomy_models"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_anatomy_meshes")),
        sa.UniqueConstraint("model_id", "mesh_name", name=op.f("uq_anatomy_meshes_model_id_mesh_name")),
    )
    op.create_table(
        "anatomy_no_mesh_decisions",
        sa.Column("model_id", sa.Uuid(), nullable=False),
        sa.Column("muscle_id", sa.Uuid(), nullable=False),
        sa.Column("mesh_names", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("partial", sa.Boolean(), nullable=False),
        sa.Column("decided_by", sa.Uuid(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["decided_by"],
            ["users.id"],
            name=op.f("fk_anatomy_no_mesh_decisions_decided_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["model_id"],
            ["anatomy_models.id"],
            name=op.f("fk_anatomy_no_mesh_decisions_model_id_anatomy_models"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["muscle_id"],
            ["anatomical_muscles.id"],
            name=op.f("fk_anatomy_no_mesh_decisions_muscle_id_anatomical_muscles"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("model_id", "muscle_id", name=op.f("pk_anatomy_no_mesh_decisions")),
    )
    op.create_table(
        "exercise_equipment",
        sa.Column("exercise_id", sa.Uuid(), nullable=False),
        sa.Column("equipment_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["equipment_id"],
            ["equipment.id"],
            name=op.f("fk_exercise_equipment_equipment_id_equipment"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["exercise_id"],
            ["exercises.id"],
            name=op.f("fk_exercise_equipment_exercise_id_exercises"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("exercise_id", "equipment_id", name=op.f("pk_exercise_equipment")),
    )
    op.create_index(
        op.f("ix_exercise_equipment_equipment_id"), "exercise_equipment", ["equipment_id"], unique=False
    )
    op.create_table(
        "exercise_media",
        sa.Column("exercise_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="pending", nullable=False),
        sa.Column("current_file_id", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("kind IN ('image', 'video')", name=op.f("ck_exercise_media_kind")),
        sa.CheckConstraint("status IN ('pending', 'ready', 'failed')", name=op.f("ck_exercise_media_status")),
        sa.ForeignKeyConstraint(
            ["exercise_id"],
            ["exercises.id"],
            name=op.f("fk_exercise_media_exercise_id_exercises"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_exercise_media")),
        sa.UniqueConstraint("exercise_id", "kind", name=op.f("uq_exercise_media_exercise_id_kind")),
    )
    op.create_table(
        "exercise_muscles",
        sa.Column("exercise_id", sa.Uuid(), nullable=False),
        sa.Column("muscle_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("contribution", sa.Numeric(precision=3, scale=2), nullable=True),
        sa.CheckConstraint("role IN ('primary', 'secondary')", name=op.f("ck_exercise_muscles_role")),
        sa.ForeignKeyConstraint(
            ["exercise_id"],
            ["exercises.id"],
            name=op.f("fk_exercise_muscles_exercise_id_exercises"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["muscle_id"],
            ["anatomical_muscles.id"],
            name=op.f("fk_exercise_muscles_muscle_id_anatomical_muscles"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("exercise_id", "muscle_id", name=op.f("pk_exercise_muscles")),
    )
    op.create_index(
        "ix_exercise_muscles_muscle_id_role", "exercise_muscles", ["muscle_id", "role"], unique=False
    )
    op.create_table(
        "meal_plan_items",
        sa.Column("meal_plan_id", sa.Uuid(), nullable=False),
        sa.Column("meal", sa.Text(), nullable=False),
        sa.Column("food_id", sa.Uuid(), nullable=False),
        sa.Column("portion_id", sa.Uuid(), nullable=False),
        sa.Column("quantity", sa.Numeric(precision=6, scale=2), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "meal IN ('breakfast', 'lunch', 'snack', 'dinner')", name=op.f("ck_meal_plan_items_meal")
        ),
        sa.ForeignKeyConstraint(
            ["food_id"],
            ["nutrition_foods.id"],
            name=op.f("fk_meal_plan_items_food_id_nutrition_foods"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["meal_plan_id"],
            ["meal_plans.id"],
            name=op.f("fk_meal_plan_items_meal_plan_id_meal_plans"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["portion_id"],
            ["food_portions.id"],
            name=op.f("fk_meal_plan_items_portion_id_food_portions"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_meal_plan_items")),
        sa.UniqueConstraint(
            "meal_plan_id", "meal", "position", name=op.f("uq_meal_plan_items_meal_plan_id_meal_position")
        ),
    )
    op.create_table(
        "muscle_related",
        sa.Column("muscle_id", sa.Uuid(), nullable=False),
        sa.Column("related_muscle_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.CheckConstraint("muscle_id <> related_muscle_id", name=op.f("ck_muscle_related_not_self")),
        sa.ForeignKeyConstraint(
            ["muscle_id"],
            ["anatomical_muscles.id"],
            name=op.f("fk_muscle_related_muscle_id_anatomical_muscles"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["related_muscle_id"],
            ["anatomical_muscles.id"],
            name=op.f("fk_muscle_related_related_muscle_id_anatomical_muscles"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("muscle_id", "related_muscle_id", name=op.f("pk_muscle_related")),
    )
    op.create_table(
        "workout_plan_routines",
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.Text(), nullable=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("focus", sa.Text(), nullable=False),
        sa.Column("estimated_minutes", sa.SmallInteger(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("i18n", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.CheckConstraint("char_length(focus) <= 60", name=op.f("ck_workout_plan_routines_focus_length")),
        sa.CheckConstraint("char_length(name) <= 80", name=op.f("ck_workout_plan_routines_name_length")),
        sa.ForeignKeyConstraint(
            ["plan_id"],
            ["workout_plans.id"],
            name=op.f("fk_workout_plan_routines_plan_id_workout_plans"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workout_plan_routines")),
        sa.UniqueConstraint(
            "plan_id",
            "position",
            deferrable=True,
            initially="DEFERRED",
            name=op.f("uq_workout_plan_routines_plan_id_position"),
        ),
    )
    op.create_index(
        "uq_workout_plan_routines_key",
        "workout_plan_routines",
        ["key"],
        unique=True,
        postgresql_where=sa.text("key IS NOT NULL"),
    )
    op.create_table(
        "anatomy_model_structures",
        sa.Column("model_id", sa.Uuid(), nullable=False),
        sa.Column("mesh_id", sa.Uuid(), nullable=False),
        sa.Column("muscle_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["mesh_id"],
            ["anatomy_meshes.id"],
            name=op.f("fk_anatomy_model_structures_mesh_id_anatomy_meshes"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["model_id"],
            ["anatomy_models.id"],
            name=op.f("fk_anatomy_model_structures_model_id_anatomy_models"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["muscle_id"],
            ["anatomical_muscles.id"],
            name=op.f("fk_anatomy_model_structures_muscle_id_anatomical_muscles"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_anatomy_model_structures")),
        sa.UniqueConstraint("mesh_id", name=op.f("uq_anatomy_model_structures_mesh_id")),
    )
    op.create_index(
        "ix_anatomy_model_structures_model_id_muscle_id",
        "anatomy_model_structures",
        ["model_id", "muscle_id"],
        unique=False,
    )
    op.create_table(
        "media_files",
        sa.Column("exercise_media_id", sa.Uuid(), nullable=True),
        sa.Column("anatomy_model_id", sa.Uuid(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("bucket", sa.Text(), nullable=False),
        sa.Column("object_key", sa.Text(), nullable=False),
        sa.Column("file_name", sa.Text(), nullable=False),
        sa.Column("content_type", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("width_px", sa.Integer(), nullable=True),
        sa.Column("height_px", sa.Integer(), nullable=True),
        sa.Column("duration_s", sa.Numeric(precision=6, scale=2), nullable=True),
        sa.Column("sha256", sa.LargeBinary(), nullable=False),
        sa.Column("uploaded_by", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("char_length(file_name) <= 200", name=op.f("ck_media_files_file_name_length")),
        sa.CheckConstraint(
            "num_nonnulls(exercise_media_id, anatomy_model_id) = 1", name=op.f("ck_media_files_one_owner")
        ),
        sa.ForeignKeyConstraint(
            ["anatomy_model_id"],
            ["anatomy_models.id"],
            name=op.f("fk_media_files_anatomy_model_id_anatomy_models"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["exercise_media_id"],
            ["exercise_media.id"],
            name=op.f("fk_media_files_exercise_media_id_exercise_media"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["uploaded_by"], ["users.id"], name=op.f("fk_media_files_uploaded_by_users"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_media_files")),
        sa.UniqueConstraint(
            "exercise_media_id", "version", name=op.f("uq_media_files_exercise_media_id_version")
        ),
    )
    op.create_index(
        op.f("ix_media_files_anatomy_model_id"), "media_files", ["anatomy_model_id"], unique=False
    )
    # media_files and these two tables point at each other, so these keys come after both exist.
    op.create_foreign_key(
        op.f("fk_anatomy_models_glb_file_id_media_files"),
        "anatomy_models",
        "media_files",
        ["glb_file_id"],
        ["id"],
    )
    op.create_foreign_key(
        op.f("fk_exercise_media_current_file_id_media_files"),
        "exercise_media",
        "media_files",
        ["current_file_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_table(
        "workout_plan_exercises",
        sa.Column("routine_id", sa.Uuid(), nullable=False),
        sa.Column("exercise_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("sets", sa.SmallInteger(), nullable=False),
        sa.Column("reps", sa.Text(), nullable=False),
        sa.Column("rest_s", sa.SmallInteger(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("target_kg", sa.Numeric(precision=6, scale=2), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("i18n", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.CheckConstraint("char_length(notes) <= 200", name=op.f("ck_workout_plan_exercises_notes_length")),
        sa.CheckConstraint("char_length(reps) <= 40", name=op.f("ck_workout_plan_exercises_reps_length")),
        sa.CheckConstraint("rest_s BETWEEN 0 AND 900", name=op.f("ck_workout_plan_exercises_rest_s_range")),
        sa.CheckConstraint("sets BETWEEN 1 AND 20", name=op.f("ck_workout_plan_exercises_sets_range")),
        sa.ForeignKeyConstraint(
            ["exercise_id"],
            ["exercises.id"],
            name=op.f("fk_workout_plan_exercises_exercise_id_exercises"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["routine_id"],
            ["workout_plan_routines.id"],
            name=op.f("fk_workout_plan_exercises_routine_id_workout_plan_routines"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workout_plan_exercises")),
        sa.UniqueConstraint(
            "routine_id", "position", name=op.f("uq_workout_plan_exercises_routine_id_position")
        ),
    )
    op.create_index(
        op.f("ix_workout_plan_exercises_exercise_id"), "workout_plan_exercises", ["exercise_id"], unique=False
    )
    op.create_table(
        "workout_plan_schedule",
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("weekday", sa.Text(), nullable=False),
        sa.Column("routine_id", sa.Uuid(), nullable=True),
        sa.CheckConstraint(
            "weekday IN ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')",
            name=op.f("ck_workout_plan_schedule_weekday"),
        ),
        sa.ForeignKeyConstraint(
            ["plan_id"],
            ["workout_plans.id"],
            name=op.f("fk_workout_plan_schedule_plan_id_workout_plans"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["routine_id"],
            ["workout_plan_routines.id"],
            name=op.f("fk_workout_plan_schedule_routine_id_workout_plan_routines"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("plan_id", "weekday", name=op.f("pk_workout_plan_schedule")),
    )
    op.add_column("profiles", sa.Column("active_plan_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_profiles_active_plan_id_workout_plans"),
        "profiles",
        "workout_plans",
        ["active_plan_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(op.f("ix_profiles_active_plan_id"), "profiles", ["active_plan_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_profiles_active_plan_id"), table_name="profiles")
    op.drop_constraint(op.f("fk_profiles_active_plan_id_workout_plans"), "profiles", type_="foreignkey")
    op.drop_column("profiles", "active_plan_id")
    op.drop_table("workout_plan_schedule")
    op.drop_index(op.f("ix_workout_plan_exercises_exercise_id"), table_name="workout_plan_exercises")
    op.drop_table("workout_plan_exercises")
    op.drop_constraint(
        op.f("fk_exercise_media_current_file_id_media_files"), "exercise_media", type_="foreignkey"
    )
    op.drop_constraint(
        op.f("fk_anatomy_models_glb_file_id_media_files"), "anatomy_models", type_="foreignkey"
    )
    op.drop_index(op.f("ix_media_files_anatomy_model_id"), table_name="media_files")
    op.drop_table("media_files")
    op.drop_index("ix_anatomy_model_structures_model_id_muscle_id", table_name="anatomy_model_structures")
    op.drop_table("anatomy_model_structures")
    op.drop_index(
        "uq_workout_plan_routines_key",
        table_name="workout_plan_routines",
        postgresql_where=sa.text("key IS NOT NULL"),
    )
    op.drop_table("workout_plan_routines")
    op.drop_table("muscle_related")
    op.drop_table("meal_plan_items")
    op.drop_index("ix_exercise_muscles_muscle_id_role", table_name="exercise_muscles")
    op.drop_table("exercise_muscles")
    op.drop_table("exercise_media")
    op.drop_index(op.f("ix_exercise_equipment_equipment_id"), table_name="exercise_equipment")
    op.drop_table("exercise_equipment")
    op.drop_table("anatomy_no_mesh_decisions")
    op.drop_table("anatomy_meshes")
    op.drop_index(
        "uq_workout_plans_owner_user_id_client_id",
        table_name="workout_plans",
        postgresql_where=sa.text("owner_user_id IS NOT NULL"),
    )
    op.drop_index("ix_workout_plans_kind_status", table_name="workout_plans")
    op.drop_table("workout_plans")
    op.drop_index(op.f("ix_media_uploads_user_id"), table_name="media_uploads")
    op.drop_index("ix_media_uploads_status_expires_at", table_name="media_uploads")
    op.drop_table("media_uploads")
    op.drop_table("food_portions")
    op.drop_index("ix_exercises_status_category", table_name="exercises")
    op.drop_index(
        "ix_exercises_name_trgm",
        table_name="exercises",
        postgresql_using="gin",
        postgresql_ops={"name": "gin_trgm_ops"},
    )
    op.drop_index(op.f("ix_exercises_difficulty"), table_name="exercises")
    op.drop_table("exercises")
    op.drop_index(
        "uq_anatomy_models_body_draft",
        table_name="anatomy_models",
        postgresql_where=sa.text("status = 'draft'"),
    )
    op.drop_index(
        "uq_anatomy_models_body_current",
        table_name="anatomy_models",
        postgresql_where=sa.text("status = 'current'"),
    )
    op.drop_table("anatomy_models")
    op.drop_index(op.f("ix_anatomical_muscles_group_id"), table_name="anatomical_muscles")
    op.drop_table("anatomical_muscles")
    op.drop_table("workout_categories")
    op.drop_table("subscription_products")
    op.drop_index(
        "ix_nutrition_foods_hindi_name_trgm",
        table_name="nutrition_foods",
        postgresql_using="gin",
        postgresql_ops={"hindi_name": "gin_trgm_ops"},
    )
    op.drop_index(
        "ix_nutrition_foods_display_name_trgm",
        table_name="nutrition_foods",
        postgresql_using="gin",
        postgresql_ops={"display_name": "gin_trgm_ops"},
    )
    op.drop_table("nutrition_foods")
    op.drop_table("muscle_groups")
    op.drop_table("meal_plans")
    op.drop_table("featured_items")
    op.drop_table("equipment")
    op.drop_table("anatomy_bodies")
