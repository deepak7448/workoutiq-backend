"""Subscriptions (BUILD_PLAN phase 8, DECISIONS D-4 = A: Google Play Billing + App Store).

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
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
    op.create_index("ix_subscriptions_user_id_status", "subscriptions", ["user_id", "status"], unique=False)
    op.create_table(
        "subscription_events",
        sa.Column("store", sa.Text(), nullable=False),
        sa.Column("event_id", sa.Text(), nullable=False),
        sa.Column("subscription_id", sa.Uuid(), nullable=True),
        sa.Column("event_type", sa.Text(), nullable=False),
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
        op.f("ix_subscription_events_subscription_id"),
        "subscription_events",
        ["subscription_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_subscription_events_subscription_id"), table_name="subscription_events")
    op.drop_table("subscription_events")
    op.drop_index("ix_subscriptions_user_id_status", table_name="subscriptions")
    op.drop_table("subscriptions")
