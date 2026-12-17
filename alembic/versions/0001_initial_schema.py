"""The whole schema in one step.

On 2026-12-16 it replaced the 27 migrations written before any environment was deployed (user decision).
Autogenerate wrote the tables. Written by hand, because autogenerate leaves them out: the extensions, the
`workout_history` view, the triggers that keep `audit_logs` append-only, and the foreign key that closes the
circle between `exercise_media` and `media_files`.

Revision ID: 0001
Revises:
Create Date: 2026-12-16 18:51:24.100945
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EXERCISE_MEDIA_FILE = "fk_exercise_media_current_file_id_media_files"
EXTENSIONS = ("pgcrypto", "citext", "pg_trgm", "btree_gist")

# One place to page through History. set_count counts done sets, as the phone's History does.
# Imports are shown as the phone shows them (wearables_service.dart historyImports): kept as a separate
# workout, or not overlapping any logged workout. They have no name or sets: `name` carries the type key,
# which the app puts in its own words.
WORKOUT_HISTORY = """
CREATE VIEW workout_history AS
SELECT w.id, w.user_id, w.client_uuid, 'app'::text AS source, w.name, w.started_at, w.tz_offset_min,
       w.duration_s,
       (SELECT count(*) FROM workout_exercises e WHERE e.user_workout_id = w.id)::int AS exercise_count,
       (SELECT count(*) FROM workout_sets s WHERE s.user_workout_id = w.id AND s.done)::int AS set_count
FROM user_workouts w
UNION ALL
SELECT i.id, i.user_id, NULL::uuid, 'imported'::text, i.type, i.started_at, i.tz_offset_min, i.duration_s,
       0, 0
FROM imported_workouts i
WHERE i.duplicate_choice = 'keep_both'
   OR (i.duplicate_choice IS NULL AND i.overlaps_workout_client_uuid IS NULL)
"""

# Nobody changes the audit log, whatever the code does: every UPDATE and TRUNCATE is refused, and a DELETE too
# unless the row is older than 2 years (the retention job).
AUDIT_APPEND_ONLY = (
    "CREATE FUNCTION audit_logs_append_only() RETURNS trigger LANGUAGE plpgsql AS $$"
    " BEGIN"
    " IF TG_OP = 'DELETE' AND OLD.created_at < now() - interval '2 years' THEN RETURN OLD; END IF;"
    " RAISE EXCEPTION 'audit_logs is append-only' USING ERRCODE = 'insufficient_privilege';"
    " END $$",
    "CREATE TRIGGER audit_logs_append_only BEFORE UPDATE OR DELETE ON audit_logs"
    " FOR EACH ROW EXECUTE FUNCTION audit_logs_append_only()",
    # A row trigger doesn't fire on TRUNCATE.
    "CREATE FUNCTION audit_logs_no_truncate() RETURNS trigger LANGUAGE plpgsql AS $$"
    " BEGIN RAISE EXCEPTION 'audit_logs is append-only' USING ERRCODE = 'insufficient_privilege'; END $$",
    "CREATE TRIGGER audit_logs_no_truncate BEFORE TRUNCATE ON audit_logs"
    " FOR EACH STATEMENT EXECUTE FUNCTION audit_logs_no_truncate()",
)


def upgrade() -> None:
    for name in EXTENSIONS:
        op.execute(f"CREATE EXTENSION IF NOT EXISTS {name}")

    op.create_table(
        "audit_logs",
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column("actor_role", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("target_type", sa.Text(), nullable=False),
        sa.Column("target_id", sa.Text(), nullable=False),
        sa.Column("target_version", sa.Integer(), nullable=True),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.CheckConstraint("char_length(action) <= 60", name=op.f("ck_audit_logs_action_length")),
        sa.CheckConstraint("char_length(target_id) <= 120", name=op.f("ck_audit_logs_target_id_length")),
        sa.CheckConstraint("char_length(target_type) <= 30", name=op.f("ck_audit_logs_target_type_length")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_logs")),
    )
    op.create_index("ix_audit_logs_created_at_id", "audit_logs", ["created_at", "id"], unique=False)
    op.create_table(
        "coach_spend_monthly",
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("cost_inr", sa.Numeric(precision=12, scale=4), nullable=False),
        sa.PrimaryKeyConstraint("month", name=op.f("pk_coach_spend_monthly")),
    )
    op.create_table(
        "configuration",
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("value", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "key IN ('coach_enabled', 'form_check_enabled', 'maintenance_message', 'min_app_version', "
            "'grievance_contact', 'catalog_version', 'client_names', 'limits', 'image_sizes', 'plans', "
            "'uploads', 'coach', 'sandbox_purchase_accounts', 'retention')",
            name=op.f("ck_configuration_key"),
        ),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_configuration")),
    )
    op.create_table(
        "deletion_log",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("scope", sa.Text(), server_default="account", nullable=False),
        sa.Column(
            "requested_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("purge_attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.CheckConstraint("scope IN ('account')", name=op.f("ck_deletion_log_scope")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_deletion_log")),
        sa.UniqueConstraint("user_id", name=op.f("uq_deletion_log_user_id")),
    )
    op.create_index(
        "ix_deletion_log_unpurged",
        "deletion_log",
        ["purge_attempts", "requested_at"],
        unique=False,
        postgresql_where=sa.text("purged_at IS NULL"),
    )
    op.create_table(
        "equipment",
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("i18n", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("position", sa.Integer(), server_default="0", nullable=False),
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
        "users",
        sa.Column("email", postgresql.CITEXT(), nullable=False),
        sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("password_hash", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), server_default="active", nullable=False),
        sa.Column("last_active_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("restored_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("status IN ('active', 'suspended', 'deleted')", name=op.f("ck_users_status")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("email", name=op.f("uq_users_email")),
    )
    op.create_index("ix_users_created_at_id", "users", ["created_at", "id"], unique=False)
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
        sa.Column("position", sa.Integer(), server_default="0", nullable=False),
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
        "activity_daily_summaries",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("metric", sa.Text(), nullable=False),
        sa.Column("value", sa.Numeric(precision=9, scale=2), nullable=False),
        sa.Column("source_platform", sa.Text(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "metric IN ('steps', 'distance', 'active_energy', 'exercise_duration', 'sleep_duration')",
            name=op.f("ck_activity_daily_summaries_metric"),
        ),
        sa.CheckConstraint(
            "source_platform IN ('health_connect', 'healthkit')",
            name=op.f("ck_activity_daily_summaries_source_platform"),
        ),
        sa.CheckConstraint("value >= 0", name=op.f("ck_activity_daily_summaries_value")),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_activity_daily_summaries_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_activity_daily_summaries")),
        sa.UniqueConstraint(
            "user_id", "day", "metric", name=op.f("uq_activity_daily_summaries_user_id_day_metric")
        ),
    )
    op.create_table(
        "activity_goals",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("metric", sa.Text(), nullable=False),
        sa.Column("target", sa.Integer(), nullable=False),
        sa.Column("period", sa.Text(), nullable=False),
        sa.Column("active", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("metric IN ('steps', 'active_minutes')", name=op.f("ck_activity_goals_metric")),
        sa.CheckConstraint("period IN ('daily', 'weekly')", name=op.f("ck_activity_goals_period")),
        sa.CheckConstraint("target BETWEEN 1 AND 1400000", name=op.f("ck_activity_goals_target")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_activity_goals_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_activity_goals")),
    )
    op.create_index("ix_activity_goals_user_id", "activity_goals", ["user_id"], unique=False)
    op.create_index(
        "uq_activity_goals_active",
        "activity_goals",
        ["user_id", "metric", "period"],
        unique=True,
        postgresql_where=sa.text("active"),
    )
    op.create_table(
        "activity_sessions",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("source_platform", sa.Text(), nullable=False),
        sa.Column("source_record_id", sa.Text(), nullable=False),
        sa.Column("session_type", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("tz_offset_min", sa.SmallInteger(), nullable=False),
        sa.Column("duration_s", sa.Integer(), nullable=False),
        sa.Column("distance_m", sa.Numeric(precision=9, scale=2), nullable=True),
        sa.Column("active_energy_kcal", sa.Numeric(precision=9, scale=2), nullable=True),
        sa.Column("source_app", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "session_type IN ('walking', 'running', 'cycling', 'other')",
            name=op.f("ck_activity_sessions_session_type"),
        ),
        sa.CheckConstraint(
            "source_platform IN ('health_connect', 'healthkit')",
            name=op.f("ck_activity_sessions_source_platform"),
        ),
        sa.CheckConstraint("active_energy_kcal >= 0", name=op.f("ck_activity_sessions_active_energy_kcal")),
        sa.CheckConstraint(
            "char_length(source_app) <= 120", name=op.f("ck_activity_sessions_source_app_length")
        ),
        sa.CheckConstraint(
            "char_length(source_record_id) <= 255", name=op.f("ck_activity_sessions_source_record_id_length")
        ),
        sa.CheckConstraint("distance_m >= 0", name=op.f("ck_activity_sessions_distance_m")),
        sa.CheckConstraint("duration_s BETWEEN 1 AND 86400", name=op.f("ck_activity_sessions_duration_s")),
        sa.CheckConstraint(
            "tz_offset_min BETWEEN -1080 AND 1080", name=op.f("ck_activity_sessions_tz_offset_min")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_activity_sessions_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_activity_sessions")),
        sa.UniqueConstraint(
            "user_id",
            "source_platform",
            "source_record_id",
            name=op.f("uq_activity_sessions_user_id_source_platform_source_record_id"),
        ),
    )
    op.create_index(
        "ix_activity_sessions_user_id_started_at_id",
        "activity_sessions",
        ["user_id", "started_at", "id"],
        unique=False,
    )
    op.create_table(
        "auth_identities",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("provider IN ('google', 'apple')", name=op.f("ck_auth_identities_provider")),
        sa.CheckConstraint("char_length(subject) <= 255", name=op.f("ck_auth_identities_subject_length")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_auth_identities_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_auth_identities")),
        sa.UniqueConstraint("provider", "subject", name=op.f("uq_auth_identities_provider_subject")),
    )
    op.create_index(op.f("ix_auth_identities_user_id"), "auth_identities", ["user_id"], unique=False)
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
        "coach_conversations",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("char_length(title) <= 80", name=op.f("ck_coach_conversations_title_length")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_coach_conversations_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_coach_conversations")),
    )
    op.create_index(
        "ix_coach_conversations_user_id_updated_at_id",
        "coach_conversations",
        ["user_id", "updated_at", "id"],
        unique=False,
    )
    op.create_table(
        "coach_usage_daily",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("messages", sa.Integer(), nullable=False),
        sa.Column("fixed_replies", sa.Integer(), nullable=False),
        sa.Column("tokens", sa.Integer(), nullable=False),
        sa.Column("cost_inr", sa.Numeric(precision=12, scale=4), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_coach_usage_daily_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", "day", name=op.f("pk_coach_usage_daily")),
    )
    op.create_table(
        "connected_health_sources",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("platform", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("granted_types", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("last_sync_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "platform IN ('health_connect', 'healthkit')", name=op.f("ck_connected_health_sources_platform")
        ),
        sa.CheckConstraint(
            "status IN ('connected', 'disconnected')", name=op.f("ck_connected_health_sources_status")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_connected_health_sources_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_connected_health_sources")),
        sa.UniqueConstraint("user_id", "platform", name=op.f("uq_connected_health_sources_user_id_platform")),
    )
    op.create_table(
        "data_exports",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.Text(), server_default="queued", nullable=False),
        sa.Column("object_key", sa.Text(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "status IN ('queued', 'building', 'ready', 'failed', 'expired')",
            name=op.f("ck_data_exports_status"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_data_exports_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_data_exports")),
    )
    op.create_index("ix_data_exports_created_at", "data_exports", ["created_at"], unique=False)
    op.create_index(
        "ix_data_exports_expires_at",
        "data_exports",
        ["expires_at"],
        unique=False,
        postgresql_where=sa.text("status = 'ready'"),
    )
    op.create_index(op.f("ix_data_exports_user_id"), "data_exports", ["user_id"], unique=False)
    op.create_index(
        "uq_data_exports_user_id_running",
        "data_exports",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'building')"),
    )
    op.create_table(
        "email_codes",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("code_hmac", sa.LargeBinary(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.CheckConstraint(
            "purpose IN ('verify_email', 'reset_password')", name=op.f("ck_email_codes_purpose")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_email_codes_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_email_codes")),
    )
    op.create_index("ix_email_codes_expires_at", "email_codes", ["expires_at"], unique=False)
    op.create_index(
        "ix_email_codes_user_id_purpose_created_at",
        "email_codes",
        ["user_id", "purpose", "created_at"],
        unique=False,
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
        sa.Column("admin_edited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("i18n", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("position", sa.Integer(), server_default="0", nullable=False),
        sa.CheckConstraint(
            "difficulty IN ('beginner', 'intermediate', 'advanced')", name=op.f("ck_exercises_difficulty")
        ),
        sa.CheckConstraint("equipment_match IN ('all', 'any')", name=op.f("ck_exercises_equipment_match")),
        sa.CheckConstraint(
            "exercise_type IN ('compound', 'isolation', 'stretching', 'cardio')",
            name=op.f("ck_exercises_exercise_type"),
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
        "heart_rate_summaries",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("subject_kind", sa.Text(), nullable=False),
        sa.Column("subject_ref", sa.Text(), nullable=False),
        sa.Column("average_bpm", sa.SmallInteger(), nullable=False),
        sa.Column("max_bpm", sa.SmallInteger(), nullable=False),
        sa.Column("device_name", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "subject_kind IN ('workout', 'imported')", name=op.f("ck_heart_rate_summaries_subject_kind")
        ),
        sa.CheckConstraint(
            "average_bpm BETWEEN 25 AND 250", name=op.f("ck_heart_rate_summaries_average_bpm")
        ),
        sa.CheckConstraint(
            "char_length(device_name) <= 248", name=op.f("ck_heart_rate_summaries_device_name_length")
        ),
        sa.CheckConstraint(
            "char_length(subject_ref) <= 270", name=op.f("ck_heart_rate_summaries_subject_ref_length")
        ),
        sa.CheckConstraint(
            "max_bpm >= average_bpm", name=op.f("ck_heart_rate_summaries_max_not_below_average")
        ),
        sa.CheckConstraint("max_bpm BETWEEN 25 AND 250", name=op.f("ck_heart_rate_summaries_max_bpm")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_heart_rate_summaries_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_heart_rate_summaries")),
        sa.UniqueConstraint(
            "user_id",
            "subject_kind",
            "subject_ref",
            name=op.f("uq_heart_rate_summaries_user_id_subject_kind_subject_ref"),
        ),
    )
    op.create_index(
        "ix_heart_rate_summaries_user_id_created_at_id",
        "heart_rate_summaries",
        ["user_id", "created_at", "id"],
        unique=False,
    )
    op.create_index(
        "ix_heart_rate_summaries_workout_created_at",
        "heart_rate_summaries",
        ["created_at"],
        unique=False,
        postgresql_where=sa.text("subject_kind = 'workout'"),
    )
    op.create_table(
        "imported_workouts",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("source_platform", sa.Text(), nullable=False),
        sa.Column("source_record_id", sa.Text(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("tz_offset_min", sa.SmallInteger(), nullable=False),
        sa.Column("duration_s", sa.Integer(), nullable=False),
        sa.Column("recorded_by", sa.Text(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("duplicate_choice", sa.Text(), nullable=True),
        sa.Column("overlaps_workout_client_uuid", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "duplicate_choice IN ('merge', 'keep_both')", name=op.f("ck_imported_workouts_duplicate_choice")
        ),
        sa.CheckConstraint(
            "source_platform IN ('health_connect', 'healthkit')",
            name=op.f("ck_imported_workouts_source_platform"),
        ),
        sa.CheckConstraint(
            "type IN ('strength_training', 'walking', 'other')", name=op.f("ck_imported_workouts_type")
        ),
        sa.CheckConstraint("char_length(note) <= 500", name=op.f("ck_imported_workouts_note_length")),
        sa.CheckConstraint(
            "char_length(recorded_by) <= 120", name=op.f("ck_imported_workouts_recorded_by_length")
        ),
        sa.CheckConstraint(
            "char_length(source_record_id) <= 255", name=op.f("ck_imported_workouts_source_record_id_length")
        ),
        sa.CheckConstraint("duration_s BETWEEN 1 AND 86400", name=op.f("ck_imported_workouts_duration_s")),
        sa.CheckConstraint(
            "tz_offset_min BETWEEN -1080 AND 1080", name=op.f("ck_imported_workouts_tz_offset_min")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_imported_workouts_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_imported_workouts")),
        sa.UniqueConstraint(
            "user_id",
            "source_platform",
            "source_record_id",
            name=op.f("uq_imported_workouts_user_id_source_platform_source_record_id"),
        ),
    )
    op.create_index(
        "ix_imported_workouts_user_id_started_at_id",
        "imported_workouts",
        ["user_id", "started_at", "id"],
        unique=False,
    )
    op.create_table(
        "media_uploads",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("client_uuid", sa.Uuid(), nullable=True),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("target_ref", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("declared_type", sa.Text(), nullable=False),
        sa.Column("declared_size", sa.BigInteger(), nullable=False),
        sa.Column("staging_key", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "purpose IN ('exercise_image', 'exercise_video', 'progress_photo', 'profile_photo')",
            name=op.f("ck_media_uploads_purpose"),
        ),
        sa.CheckConstraint(
            "status IN ('awaiting_upload', 'pending', 'ready', 'rejected', 'expired')",
            name=op.f("ck_media_uploads_status"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_media_uploads_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_media_uploads")),
        sa.UniqueConstraint("user_id", "client_uuid", name=op.f("uq_media_uploads_user_id_client_uuid")),
    )
    op.create_index("ix_media_uploads_expires_at", "media_uploads", ["expires_at"], unique=False)
    op.create_index(op.f("ix_media_uploads_user_id"), "media_uploads", ["user_id"], unique=False)
    op.create_table(
        "muscle_groups",
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("group_word", sa.Text(), nullable=False),
        sa.Column("icon", sa.Text(), nullable=True),
        sa.Column("icon_label", sa.Text(), nullable=True),
        sa.Column("sort_order", sa.SmallInteger(), nullable=False),
        sa.Column("custom", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("admin_edited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.CheckConstraint("char_length(icon) <= 300", name=op.f("ck_muscle_groups_icon_length")),
        sa.CheckConstraint("char_length(icon_label) <= 80", name=op.f("ck_muscle_groups_icon_label_length")),
        sa.ForeignKeyConstraint(
            ["updated_by"], ["users.id"], name=op.f("fk_muscle_groups_updated_by_users"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_muscle_groups")),
        sa.UniqueConstraint("display_name", name=op.f("uq_muscle_groups_display_name")),
        sa.UniqueConstraint("key", name=op.f("uq_muscle_groups_key")),
    )
    op.create_table(
        "notification_preferences",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("reminder_time", sa.Time(), nullable=False),
        sa.Column("workout_reminders", sa.Boolean(), nullable=False),
        sa.Column("scheduled_workouts", sa.Boolean(), nullable=False),
        sa.Column("hydration_reminders", sa.Boolean(), nullable=False),
        sa.Column("workout_completion", sa.Boolean(), nullable=False),
        sa.Column("progress_reports", sa.Boolean(), nullable=False),
        sa.Column("personal_records", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_notification_preferences_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_notification_preferences")),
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
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("admin_edited_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
            name=op.f("fk_nutrition_foods_updated_by_users"),
            ondelete="SET NULL",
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
        "progress_photos",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("client_uuid", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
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
        sa.UniqueConstraint("user_id", "client_uuid", name=op.f("uq_progress_photos_user_id_client_uuid")),
    )
    op.create_index(
        "ix_progress_photos_user_id_taken_on_id",
        "progress_photos",
        ["user_id", "taken_on", "id"],
        unique=False,
    )
    op.create_table(
        "refresh_tokens",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("family_id", sa.Uuid(), nullable=False),
        sa.Column("client", sa.Text(), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column(
            "last_used_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.CheckConstraint("client IN ('mobile', 'admin')", name=op.f("ck_refresh_tokens_client")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_refresh_tokens_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_refresh_tokens")),
        sa.UniqueConstraint("user_id", name=op.f("uq_refresh_tokens_user_id")),
    )
    op.create_index("ix_refresh_tokens_expires_at", "refresh_tokens", ["expires_at"], unique=False)
    op.create_table(
        "subscriptions",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("store", sa.Text(), nullable=False),
        sa.Column("product_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("original_transaction_ref", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("current_period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("auto_renews", sa.Boolean(), nullable=False),
        sa.Column("environment", sa.Text(), nullable=False),
        sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "environment IN ('sandbox', 'production')", name=op.f("ck_subscriptions_environment")
        ),
        sa.CheckConstraint(
            "status IN ('active', 'in_grace', 'on_hold', 'cancelled', 'expired', 'refunded', 'revoked')",
            name=op.f("ck_subscriptions_status"),
        ),
        sa.CheckConstraint("store IN ('google_play', 'app_store')", name=op.f("ck_subscriptions_store")),
        sa.CheckConstraint(
            "char_length(original_transaction_ref) <= 64",
            name=op.f("ck_subscriptions_original_transaction_ref_length"),
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["subscription_products.id"],
            name=op.f("fk_subscriptions_product_id_subscription_products"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_subscriptions_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_subscriptions")),
        sa.UniqueConstraint(
            "store", "original_transaction_ref", name=op.f("uq_subscriptions_store_original_transaction_ref")
        ),
    )
    op.create_index(
        "ix_subscriptions_lapse_sweep",
        "subscriptions",
        ["store", "current_period_end"],
        unique=False,
        postgresql_where=sa.text("status IN ('active', 'in_grace', 'cancelled')"),
    )
    op.create_index(op.f("ix_subscriptions_product_id"), "subscriptions", ["product_id"], unique=False)
    op.create_index(
        "ix_subscriptions_store_current_period_end",
        "subscriptions",
        ["store", "current_period_end"],
        unique=False,
    )
    op.create_index("ix_subscriptions_user_id_status", "subscriptions", ["user_id", "status"], unique=False)
    op.create_table(
        "user_consents",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("version", sa.Text(), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "kind IN ('terms', 'privacy_notice', 'heart_rate', 'activity')",
            name=op.f("ck_user_consents_kind"),
        ),
        sa.CheckConstraint("char_length(version) <= 20", name=op.f("ck_user_consents_version_length")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_user_consents_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_consents")),
    )
    op.create_index("ix_user_consents_user_id_kind", "user_consents", ["user_id", "kind"], unique=False)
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
            "goal IN ('muscle_building', 'fat_loss', 'strength', 'general_fitness', 'muscle_definition', "
            "'weight_maintenance')",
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
        "user_roles",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("granted_by", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("role IN ('admin', 'content_editor', 'support')", name=op.f("ck_user_roles_role")),
        sa.ForeignKeyConstraint(
            ["granted_by"], ["users.id"], name=op.f("fk_user_roles_granted_by_users"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_user_roles_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_roles")),
        sa.UniqueConstraint("user_id", name=op.f("uq_user_roles_user_id")),
    )
    op.create_index(op.f("ix_user_roles_granted_by"), "user_roles", ["granted_by"], unique=False)
    op.create_table(
        "user_settings",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("theme", sa.Text(), server_default="dark", nullable=False),
        sa.Column("language", sa.Text(), server_default="en", nullable=False),
        sa.Column("hr_to_account", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("hr_to_account_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("activity_to_account", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("activity_to_account_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("language IN ('en', 'hi')", name=op.f("ck_user_settings_language")),
        sa.CheckConstraint("theme IN ('dark', 'light', 'system')", name=op.f("ck_user_settings_theme")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_user_settings_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_user_settings")),
    )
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
    op.create_index("ix_user_workouts_started_at", "user_workouts", ["started_at"], unique=False)
    op.create_index(
        "ix_user_workouts_user_id_started_at_id",
        "user_workouts",
        ["user_id", "started_at", "id"],
        unique=False,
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
        "workout_plans",
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("key", sa.Text(), nullable=True),
        sa.Column("owner_user_id", sa.Uuid(), nullable=True),
        sa.Column("client_id", sa.Text(), nullable=True),
        sa.Column("source_routine_ref", sa.Text(), nullable=True),
        sa.Column("tz_offset_min", sa.SmallInteger(), nullable=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("category_id", sa.Uuid(), nullable=True),
        sa.Column("level", sa.Text(), nullable=True),
        sa.Column("weeks", sa.SmallInteger(), nullable=True),
        sa.Column("days_per_week", sa.SmallInteger(), nullable=True),
        sa.Column("access", sa.Text(), server_default="free", nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), server_default="draft", nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("admin_edited_at", sa.DateTime(timezone=True), nullable=True),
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
            "kind <> 'program' OR (owner_user_id IS NULL AND key IS NOT NULL AND category_id IS NOT NULL "
            "AND level IS NOT NULL AND days_per_week IS NOT NULL AND description IS NOT NULL)",
            name=op.f("ck_workout_plans_program_is_complete"),
        ),
        sa.CheckConstraint("kind IN ('program', 'custom_routine')", name=op.f("ck_workout_plans_kind")),
        sa.CheckConstraint("status IN ('draft', 'published')", name=op.f("ck_workout_plans_status")),
        sa.CheckConstraint("char_length(client_id) <= 64", name=op.f("ck_workout_plans_client_id_length")),
        sa.CheckConstraint(
            "char_length(description) <= 600", name=op.f("ck_workout_plans_description_length")
        ),
        sa.CheckConstraint("char_length(name) <= 80", name=op.f("ck_workout_plans_name_length")),
        sa.CheckConstraint(
            "char_length(source_routine_ref) <= 64", name=op.f("ck_workout_plans_source_routine_ref_length")
        ),
        sa.CheckConstraint(
            "tz_offset_min BETWEEN -1080 AND 1080", name=op.f("ck_workout_plans_tz_offset_min")
        ),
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
        sa.ForeignKeyConstraint(
            ["updated_by"], ["users.id"], name=op.f("fk_workout_plans_updated_by_users"), ondelete="SET NULL"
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
        "anatomical_muscles",
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("common_name", sa.Text(), nullable=False),
        sa.Column("group_id", sa.Uuid(), nullable=False),
        sa.Column("location", sa.Text(), nullable=False),
        sa.Column("primary_function", sa.Text(), nullable=False),
        sa.Column("secondary_function", sa.Text(), nullable=True),
        sa.Column("layer", sa.Text(), nullable=False),
        sa.Column("views", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("admin_edited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("i18n", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("position", sa.Integer(), server_default="0", nullable=False),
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
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
            name=op.f("fk_anatomical_muscles_updated_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_anatomical_muscles")),
        sa.UniqueConstraint("key", name=op.f("uq_anatomical_muscles_key")),
    )
    op.create_index(op.f("ix_anatomical_muscles_group_id"), "anatomical_muscles", ["group_id"], unique=False)
    op.create_table(
        "coach_messages",
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("prompt_id", sa.Text(), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("tokens_in", sa.Integer(), nullable=True),
        sa.Column("tokens_out", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.CheckConstraint(
            "kind IN ('model', 'self_harm', 'red_flag', 'safety', 'error')",
            name=op.f("ck_coach_messages_kind"),
        ),
        sa.CheckConstraint("role IN ('user', 'assistant')", name=op.f("ck_coach_messages_role")),
        sa.CheckConstraint("char_length(content) <= 8000", name=op.f("ck_coach_messages_content_length")),
        sa.CheckConstraint("char_length(prompt_id) <= 40", name=op.f("ck_coach_messages_prompt_id_length")),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["coach_conversations.id"],
            name=op.f("fk_coach_messages_conversation_id_coach_conversations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_coach_messages_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_coach_messages")),
    )
    op.create_index(
        "ix_coach_messages_conversation_id_created_at_id",
        "coach_messages",
        ["conversation_id", "created_at", "id"],
        unique=False,
    )
    op.create_index(op.f("ix_coach_messages_user_id"), "coach_messages", ["user_id"], unique=False)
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
            ["current_file_id"],
            ["media_files.id"],
            name=op.f("fk_exercise_media_current_file_id_media_files"),
            ondelete="SET NULL",
            use_alter=True,
        ),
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
        "profiles",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("full_name", sa.Text(), nullable=True),
        sa.Column("date_of_birth", sa.Date(), nullable=True),
        sa.Column("height_cm", sa.Numeric(precision=4, scale=1), nullable=True),
        sa.Column("sex_for_formulas", sa.Text(), nullable=True),
        sa.Column("anatomical_model", sa.Text(), server_default="male", nullable=False),
        sa.Column("units", sa.Text(), server_default="kg", nullable=False),
        sa.Column("avatar_object_key", sa.Text(), nullable=True),
        sa.Column("active_plan_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "anatomical_model IN ('male', 'female')", name=op.f("ck_profiles_anatomical_model")
        ),
        sa.CheckConstraint(
            "sex_for_formulas IN ('male', 'female', 'prefer_not_to_say')",
            name=op.f("ck_profiles_sex_for_formulas"),
        ),
        sa.CheckConstraint("units IN ('kg', 'lb')", name=op.f("ck_profiles_units")),
        sa.CheckConstraint("char_length(full_name) <= 80", name=op.f("ck_profiles_full_name_length")),
        sa.CheckConstraint("height_cm BETWEEN 50 AND 272", name=op.f("ck_profiles_height_cm_range")),
        sa.ForeignKeyConstraint(
            ["active_plan_id"],
            ["workout_plans.id"],
            name=op.f("fk_profiles_active_plan_id_workout_plans"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_profiles_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_profiles")),
    )
    op.create_index(op.f("ix_profiles_active_plan_id"), "profiles", ["active_plan_id"], unique=False)
    op.create_index(
        "ix_profiles_full_name_trgm",
        "profiles",
        ["full_name"],
        unique=False,
        postgresql_using="gin",
        postgresql_ops={"full_name": "gin_trgm_ops"},
    )
    op.create_table(
        "subscription_events",
        sa.Column("store", sa.Text(), nullable=False),
        sa.Column("event_id", sa.Text(), nullable=False),
        sa.Column("subscription_id", sa.Uuid(), nullable=True),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("ref", sa.Text(), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.CheckConstraint(
            "store IN ('google_play', 'app_store')", name=op.f("ck_subscription_events_store")
        ),
        sa.CheckConstraint(
            "char_length(event_id) <= 128", name=op.f("ck_subscription_events_event_id_length")
        ),
        sa.CheckConstraint(
            "char_length(event_type) <= 64", name=op.f("ck_subscription_events_event_type_length")
        ),
        sa.CheckConstraint("char_length(ref) <= 64", name=op.f("ck_subscription_events_ref_length")),
        sa.ForeignKeyConstraint(
            ["subscription_id"],
            ["subscriptions.id"],
            name=op.f("fk_subscription_events_subscription_id_subscriptions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_subscription_events")),
        sa.UniqueConstraint("event_id", name=op.f("uq_subscription_events_event_id")),
    )
    op.create_index(
        "ix_subscription_events_received_at", "subscription_events", ["received_at"], unique=False
    )
    op.create_index("ix_subscription_events_store_ref", "subscription_events", ["store", "ref"], unique=False)
    op.create_index(
        op.f("ix_subscription_events_subscription_id"),
        "subscription_events",
        ["subscription_id"],
        unique=False,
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
        "workout_plan_routines",
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.Text(), nullable=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("focus", sa.Text(), nullable=False),
        sa.Column("estimated_minutes", sa.SmallInteger(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=True),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("i18n", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.CheckConstraint(
            "(archived_at IS NULL) = (position IS NOT NULL)",
            name=op.f("ck_workout_plan_routines_position_if_live"),
        ),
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
        "exercise_muscles",
        sa.Column("exercise_id", sa.Uuid(), nullable=False),
        sa.Column("muscle_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("contribution", sa.Numeric(precision=3, scale=2), nullable=True),
        sa.Column("position", sa.Integer(), server_default="0", nullable=False),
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
        "media_files",
        sa.Column("exercise_media_id", sa.Uuid(), nullable=False),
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
    op.create_table(
        "user_reports",
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="open", nullable=False),
        sa.Column("reporter_user_id", sa.Uuid(), nullable=True),
        sa.Column("target_type", sa.Text(), nullable=True),
        sa.Column("target_id", sa.Text(), nullable=True),
        sa.Column("coach_message_id", sa.Uuid(), nullable=True),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("assigned_to", sa.Uuid(), nullable=True),
        sa.Column("platform", sa.Text(), nullable=True),
        sa.Column("app_version", sa.Text(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "status IN ('open', 'in_review', 'resolved')", name=op.f("ck_user_reports_status")
        ),
        sa.CheckConstraint(
            "target_type IN ('exercise', 'food', 'program')", name=op.f("ck_user_reports_target_type")
        ),
        sa.CheckConstraint(
            "type IN ('content_error', 'bug', 'coach_answer')", name=op.f("ck_user_reports_type")
        ),
        sa.CheckConstraint("char_length(app_version) <= 20", name=op.f("ck_user_reports_app_version_length")),
        sa.CheckConstraint(
            "char_length(description) <= 1000", name=op.f("ck_user_reports_description_length")
        ),
        sa.CheckConstraint("char_length(note) <= 1000", name=op.f("ck_user_reports_note_length")),
        sa.CheckConstraint("char_length(platform) <= 20", name=op.f("ck_user_reports_platform_length")),
        sa.CheckConstraint("char_length(target_id) <= 64", name=op.f("ck_user_reports_target_id_length")),
        sa.ForeignKeyConstraint(
            ["assigned_to"], ["users.id"], name=op.f("fk_user_reports_assigned_to_users"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["coach_message_id"],
            ["coach_messages.id"],
            name=op.f("fk_user_reports_coach_message_id_coach_messages"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["reporter_user_id"],
            ["users.id"],
            name=op.f("fk_user_reports_reporter_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_reports")),
    )
    op.create_index(op.f("ix_user_reports_assigned_to"), "user_reports", ["assigned_to"], unique=False)
    op.create_index(
        op.f("ix_user_reports_coach_message_id"), "user_reports", ["coach_message_id"], unique=False
    )
    op.create_index(
        op.f("ix_user_reports_reporter_user_id"), "user_reports", ["reporter_user_id"], unique=False
    )
    op.create_index(
        "ix_user_reports_status_created_at", "user_reports", ["status", "created_at"], unique=False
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
        op.f("ix_progress_records_exercise_id"), "progress_records", ["exercise_id"], unique=False
    )
    op.create_index(
        op.f("ix_progress_records_workout_set_id"), "progress_records", ["workout_set_id"], unique=False
    )

    op.create_foreign_key(
        EXERCISE_MEDIA_FILE,
        "exercise_media",
        "media_files",
        ["current_file_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.execute(WORKOUT_HISTORY)
    for statement in AUDIT_APPEND_ONLY:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP VIEW workout_history")
    op.drop_constraint(EXERCISE_MEDIA_FILE, "exercise_media", type_="foreignkey")
    op.drop_index(op.f("ix_progress_records_workout_set_id"), table_name="progress_records")
    op.drop_index(op.f("ix_progress_records_exercise_id"), table_name="progress_records")
    op.drop_table("progress_records")
    op.drop_index("ix_workout_sets_workout_exercise_id_position", table_name="workout_sets")
    op.drop_table("workout_sets")
    op.drop_table("workout_plan_schedule")
    op.drop_index(op.f("ix_workout_plan_exercises_exercise_id"), table_name="workout_plan_exercises")
    op.drop_table("workout_plan_exercises")
    op.drop_index("ix_user_reports_status_created_at", table_name="user_reports")
    op.drop_index(op.f("ix_user_reports_reporter_user_id"), table_name="user_reports")
    op.drop_index(op.f("ix_user_reports_coach_message_id"), table_name="user_reports")
    op.drop_index(op.f("ix_user_reports_assigned_to"), table_name="user_reports")
    op.drop_table("user_reports")
    op.drop_index("ix_user_meals_user_id_eaten_on", table_name="user_meals")
    op.drop_index(op.f("ix_user_meals_portion_id"), table_name="user_meals")
    op.drop_index(op.f("ix_user_meals_food_id"), table_name="user_meals")
    op.drop_table("user_meals")
    op.drop_table("muscle_related")
    op.drop_table("media_files")
    op.drop_table("meal_plan_items")
    op.drop_index("ix_exercise_muscles_muscle_id_role", table_name="exercise_muscles")
    op.drop_table("exercise_muscles")
    op.drop_index(
        "uq_workout_plan_routines_key",
        table_name="workout_plan_routines",
        postgresql_where=sa.text("key IS NOT NULL"),
    )
    op.drop_table("workout_plan_routines")
    op.drop_index(op.f("ix_workout_exercises_exercise_id"), table_name="workout_exercises")
    op.drop_table("workout_exercises")
    op.drop_index(op.f("ix_subscription_events_subscription_id"), table_name="subscription_events")
    op.drop_index("ix_subscription_events_store_ref", table_name="subscription_events")
    op.drop_index("ix_subscription_events_received_at", table_name="subscription_events")
    op.drop_table("subscription_events")
    op.drop_index(
        "ix_profiles_full_name_trgm",
        table_name="profiles",
        postgresql_using="gin",
        postgresql_ops={"full_name": "gin_trgm_ops"},
    )
    op.drop_index(op.f("ix_profiles_active_plan_id"), table_name="profiles")
    op.drop_table("profiles")
    op.drop_table("food_portions")
    op.drop_index(op.f("ix_favorite_exercises_exercise_id"), table_name="favorite_exercises")
    op.drop_table("favorite_exercises")
    op.drop_table("exercise_media")
    op.drop_index(op.f("ix_exercise_equipment_equipment_id"), table_name="exercise_equipment")
    op.drop_table("exercise_equipment")
    op.drop_index(op.f("ix_coach_messages_user_id"), table_name="coach_messages")
    op.drop_index("ix_coach_messages_conversation_id_created_at_id", table_name="coach_messages")
    op.drop_table("coach_messages")
    op.drop_index(op.f("ix_anatomical_muscles_group_id"), table_name="anatomical_muscles")
    op.drop_table("anatomical_muscles")
    op.drop_index(
        "uq_workout_plans_owner_user_id_client_id",
        table_name="workout_plans",
        postgresql_where=sa.text("owner_user_id IS NOT NULL"),
    )
    op.drop_index("ix_workout_plans_kind_status", table_name="workout_plans")
    op.drop_table("workout_plans")
    op.drop_table("water_logs")
    op.drop_index("ix_user_workouts_user_id_started_at_id", table_name="user_workouts")
    op.drop_index("ix_user_workouts_started_at", table_name="user_workouts")
    op.drop_table("user_workouts")
    op.drop_table("user_settings")
    op.drop_index(op.f("ix_user_roles_granted_by"), table_name="user_roles")
    op.drop_table("user_roles")
    op.drop_table("user_goals")
    op.drop_index("ix_user_consents_user_id_kind", table_name="user_consents")
    op.drop_table("user_consents")
    op.drop_index("ix_subscriptions_user_id_status", table_name="subscriptions")
    op.drop_index("ix_subscriptions_store_current_period_end", table_name="subscriptions")
    op.drop_index(op.f("ix_subscriptions_product_id"), table_name="subscriptions")
    op.drop_index(
        "ix_subscriptions_lapse_sweep",
        table_name="subscriptions",
        postgresql_where=sa.text("status IN ('active', 'in_grace', 'cancelled')"),
    )
    op.drop_table("subscriptions")
    op.drop_index("ix_refresh_tokens_expires_at", table_name="refresh_tokens")
    op.drop_table("refresh_tokens")
    op.drop_index("ix_progress_photos_user_id_taken_on_id", table_name="progress_photos")
    op.drop_table("progress_photos")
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
    op.drop_table("notification_preferences")
    op.drop_table("muscle_groups")
    op.drop_index(op.f("ix_media_uploads_user_id"), table_name="media_uploads")
    op.drop_index("ix_media_uploads_expires_at", table_name="media_uploads")
    op.drop_table("media_uploads")
    op.drop_index("ix_imported_workouts_user_id_started_at_id", table_name="imported_workouts")
    op.drop_table("imported_workouts")
    op.drop_index(
        "ix_heart_rate_summaries_workout_created_at",
        table_name="heart_rate_summaries",
        postgresql_where=sa.text("subject_kind = 'workout'"),
    )
    op.drop_index("ix_heart_rate_summaries_user_id_created_at_id", table_name="heart_rate_summaries")
    op.drop_table("heart_rate_summaries")
    op.drop_index("ix_exercises_status_category", table_name="exercises")
    op.drop_index(
        "ix_exercises_name_trgm",
        table_name="exercises",
        postgresql_using="gin",
        postgresql_ops={"name": "gin_trgm_ops"},
    )
    op.drop_index(op.f("ix_exercises_difficulty"), table_name="exercises")
    op.drop_table("exercises")
    op.drop_index("ix_email_codes_user_id_purpose_created_at", table_name="email_codes")
    op.drop_index("ix_email_codes_expires_at", table_name="email_codes")
    op.drop_table("email_codes")
    op.drop_index(
        "uq_data_exports_user_id_running",
        table_name="data_exports",
        postgresql_where=sa.text("status IN ('queued', 'building')"),
    )
    op.drop_index(op.f("ix_data_exports_user_id"), table_name="data_exports")
    op.drop_index(
        "ix_data_exports_expires_at", table_name="data_exports", postgresql_where=sa.text("status = 'ready'")
    )
    op.drop_index("ix_data_exports_created_at", table_name="data_exports")
    op.drop_table("data_exports")
    op.drop_table("connected_health_sources")
    op.drop_table("coach_usage_daily")
    op.drop_index("ix_coach_conversations_user_id_updated_at_id", table_name="coach_conversations")
    op.drop_table("coach_conversations")
    op.drop_table("body_measurements")
    op.drop_index(op.f("ix_auth_identities_user_id"), table_name="auth_identities")
    op.drop_table("auth_identities")
    op.drop_index("ix_activity_sessions_user_id_started_at_id", table_name="activity_sessions")
    op.drop_table("activity_sessions")
    op.drop_index("uq_activity_goals_active", table_name="activity_goals", postgresql_where=sa.text("active"))
    op.drop_index("ix_activity_goals_user_id", table_name="activity_goals")
    op.drop_table("activity_goals")
    op.drop_table("activity_daily_summaries")
    op.drop_table("workout_categories")
    op.drop_index("ix_users_created_at_id", table_name="users")
    op.drop_table("users")
    op.drop_table("subscription_products")
    op.drop_table("meal_plans")
    op.drop_table("featured_items")
    op.drop_table("equipment")
    op.drop_index(
        "ix_deletion_log_unpurged", table_name="deletion_log", postgresql_where=sa.text("purged_at IS NULL")
    )
    op.drop_table("deletion_log")
    op.drop_table("configuration")
    op.drop_table("coach_spend_monthly")
    op.drop_index("ix_audit_logs_created_at_id", table_name="audit_logs")
    op.drop_table("audit_logs")
    op.execute("DROP FUNCTION audit_logs_append_only()")  # the triggers went with their table
    op.execute("DROP FUNCTION audit_logs_no_truncate()")
    for name in reversed(EXTENSIONS):
        op.execute(f"DROP EXTENSION IF EXISTS {name}")
