"""Export, delete, DPDP (BUILD_PLAN phase 10; the plan's `0012_privacy`, renumbered).

- `data_exports` (`POST /v1/me/export`) and `deletion_log` (kept through the purge, re-applied after a
  restore).
- Indexes for each nightly retention sweep (`purge_expired`): refresh tokens, email codes, staging uploads
  (replaces the unused (status, expires_at) one) and store notifications by age.
- `audit_logs` stays append-only, except that rows older than 2 years may be deleted (the retention purge,
  DECISIONS D-9). The 2 years are fixed here, so a setting can keep rows longer but never shorter.
- The `retention` configuration key (DECISIONS D-9, user decision 2026-12-12).

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-12
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | Sequence[str] | None = "0016"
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
    "image_sizes",
    "plans",
    "uploads",
    "coach",
    "sandbox_purchase_accounts",
)
NEW_CONFIG_KEYS = (*OLD_CONFIG_KEYS, "retention")

APPEND_ONLY = (
    "CREATE OR REPLACE FUNCTION audit_logs_append_only() RETURNS trigger LANGUAGE plpgsql AS $$"
    " BEGIN RAISE EXCEPTION 'audit_logs is append-only' USING ERRCODE = 'insufficient_privilege'; END $$"
)
# A DELETE of a row older than 2 years goes through (RETURN OLD); every UPDATE and every other DELETE is
# refused as before.
APPEND_ONLY_BUT_EXPIRED = (
    "CREATE OR REPLACE FUNCTION audit_logs_append_only() RETURNS trigger LANGUAGE plpgsql AS $$"
    " BEGIN"
    " IF TG_OP = 'DELETE' AND OLD.created_at < now() - interval '2 years' THEN RETURN OLD; END IF;"
    " RAISE EXCEPTION 'audit_logs is append-only' USING ERRCODE = 'insufficient_privilege';"
    " END $$"
)


def allow_config_keys(keys: tuple[str, ...]) -> None:
    op.drop_constraint(op.f("ck_configuration_key"), "configuration", type_="check")
    allowed = ", ".join(f"'{key}'" for key in keys)
    op.create_check_constraint("key", "configuration", f"key IN ({allowed})")


def upgrade() -> None:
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
    op.create_index(op.f("ix_data_exports_user_id"), "data_exports", ["user_id"], unique=False)
    op.create_index(
        "uq_data_exports_user_id_running",
        "data_exports",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'building')"),
    )
    op.create_index(
        "ix_data_exports_expires_at",
        "data_exports",
        ["expires_at"],
        unique=False,
        postgresql_where=sa.text("status = 'ready'"),
    )
    op.create_index("ix_data_exports_created_at", "data_exports", ["created_at"], unique=False)

    op.create_table(
        "deletion_log",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("scope", sa.Text(), server_default="account", nullable=False),
        sa.Column(
            "requested_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.CheckConstraint("scope IN ('account')", name=op.f("ck_deletion_log_scope")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_deletion_log")),
        sa.UniqueConstraint("user_id", name=op.f("uq_deletion_log_user_id")),
    )
    op.create_index(
        "ix_deletion_log_requested_at",
        "deletion_log",
        ["requested_at"],
        unique=False,
        postgresql_where=sa.text("purged_at IS NULL"),
    )

    op.create_index("ix_refresh_tokens_expires_at", "refresh_tokens", ["expires_at"], unique=False)
    op.create_index("ix_email_codes_expires_at", "email_codes", ["expires_at"], unique=False)
    op.drop_index(op.f("ix_media_uploads_status_expires_at"), table_name="media_uploads")
    op.create_index("ix_media_uploads_expires_at", "media_uploads", ["expires_at"], unique=False)
    op.create_index(
        "ix_subscription_events_received_at", "subscription_events", ["received_at"], unique=False
    )

    op.execute(APPEND_ONLY_BUT_EXPIRED)
    allow_config_keys(NEW_CONFIG_KEYS)


def downgrade() -> None:
    op.execute("DELETE FROM configuration WHERE key = 'retention'")
    allow_config_keys(OLD_CONFIG_KEYS)
    op.execute(APPEND_ONLY)

    op.drop_index("ix_subscription_events_received_at", table_name="subscription_events")
    op.drop_index("ix_media_uploads_expires_at", table_name="media_uploads")
    op.create_index(
        op.f("ix_media_uploads_status_expires_at"), "media_uploads", ["status", "expires_at"], unique=False
    )
    op.drop_index("ix_email_codes_expires_at", table_name="email_codes")
    op.drop_index("ix_refresh_tokens_expires_at", table_name="refresh_tokens")
    op.drop_table("deletion_log")  # drops its indexes too
    op.drop_table("data_exports")
