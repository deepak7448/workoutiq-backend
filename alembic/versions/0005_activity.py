"""Activity (BUILD_PLAN phase 4b, DECISIONS D-8 option A).

Daily totals, sessions, goals and the connected health sources (DATA_MODEL §6, §7), the "Save activity to your
account" switch on `user_settings`, and the `activity` consent kind (the switch's consent, DPDP). No raw
health records, sync logs or cursors (option A).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The naming convention makes "kind" into this name.
CONSENT_KIND = "ck_user_consents_kind"


def upgrade() -> None:
    op.drop_constraint(op.f(CONSENT_KIND), "user_consents", type_="check")
    op.create_check_constraint(
        "kind", "user_consents", "kind IN ('terms', 'privacy_notice', 'heart_rate', 'activity')"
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
    op.add_column(
        "user_settings",
        sa.Column("activity_to_account", sa.Boolean(), server_default="false", nullable=False),
    )
    op.add_column(
        "user_settings",
        sa.Column("activity_to_account_changed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.execute("DELETE FROM user_consents WHERE kind = 'activity'")
    op.drop_constraint(op.f(CONSENT_KIND), "user_consents", type_="check")
    op.create_check_constraint("kind", "user_consents", "kind IN ('terms', 'privacy_notice', 'heart_rate')")
    op.drop_column("user_settings", "activity_to_account_changed_at")
    op.drop_column("user_settings", "activity_to_account")
    op.drop_table("connected_health_sources")
    op.drop_index("ix_activity_sessions_user_id_started_at_id", table_name="activity_sessions")
    op.drop_table("activity_sessions")
    op.drop_index("uq_activity_goals_active", table_name="activity_goals", postgresql_where=sa.text("active"))
    op.drop_index("ix_activity_goals_user_id", table_name="activity_goals")
    op.drop_table("activity_goals")
    op.drop_table("activity_daily_summaries")
