"""AI coach (BUILD_PLAN phase 6, DECISIONS D-2).

Conversations, their messages, each person's daily usage with its cost, and everyone's spend per month
(DATA_MODEL §11), plus the `coach` configuration key (the cost limits).

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | Sequence[str] | None = "0007"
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
)
NEW_CONFIG_KEYS = (*OLD_CONFIG_KEYS, "coach")


def allow_config_keys(keys: tuple[str, ...]) -> None:
    op.drop_constraint(op.f("ck_configuration_key"), "configuration", type_="check")
    allowed = ", ".join(f"'{key}'" for key in keys)
    op.create_check_constraint("key", "configuration", f"key IN ({allowed})")


def upgrade() -> None:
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
        "coach_spend_monthly",
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("cost_inr", sa.Numeric(precision=12, scale=4), nullable=False),
        sa.PrimaryKeyConstraint("month", name=op.f("pk_coach_spend_monthly")),
    )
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
    # The row itself is added with its default by the next API start or `make seed` (ensure_config_defaults).
    allow_config_keys(NEW_CONFIG_KEYS)


def downgrade() -> None:
    op.execute("DELETE FROM configuration WHERE key = 'coach'")
    allow_config_keys(OLD_CONFIG_KEYS)
    op.drop_index(op.f("ix_coach_messages_user_id"), table_name="coach_messages")
    op.drop_index("ix_coach_messages_conversation_id_created_at_id", table_name="coach_messages")
    op.drop_table("coach_messages")
    op.drop_table("coach_spend_monthly")
    op.drop_table("coach_usage_daily")
    op.drop_index("ix_coach_conversations_user_id_updated_at_id", table_name="coach_conversations")
    op.drop_table("coach_conversations")
