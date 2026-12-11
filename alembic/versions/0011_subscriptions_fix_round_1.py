"""Subscriptions, fix round 1 (BUILD_PLAN phase 8).

- `subscription_events.ref`: the purchase a notification names, so a verify that links the purchase after a
  revocation arrived still applies it.
- Indexes for the `subscriptions.product_id` foreign key and for the hourly reconcile (store, period end).
- The `sandbox_purchase_accounts` configuration key (user decision 2026-12-11).

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | Sequence[str] | None = "0010"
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
)
NEW_CONFIG_KEYS = (*OLD_CONFIG_KEYS, "sandbox_purchase_accounts")


def allow_config_keys(keys: tuple[str, ...]) -> None:
    op.drop_constraint(op.f("ck_configuration_key"), "configuration", type_="check")
    allowed = ", ".join(f"'{key}'" for key in keys)
    op.create_check_constraint("key", "configuration", f"key IN ({allowed})")


def upgrade() -> None:
    op.add_column("subscription_events", sa.Column("ref", sa.Text(), nullable=True))
    op.create_check_constraint("ref_length", "subscription_events", "char_length(ref) <= 64")
    op.create_index("ix_subscription_events_store_ref", "subscription_events", ["store", "ref"], unique=False)
    op.create_index(op.f("ix_subscriptions_product_id"), "subscriptions", ["product_id"], unique=False)
    op.create_index(
        "ix_subscriptions_store_current_period_end",
        "subscriptions",
        ["store", "current_period_end"],
        unique=False,
    )
    allow_config_keys(NEW_CONFIG_KEYS)


def downgrade() -> None:
    op.execute("DELETE FROM configuration WHERE key = 'sandbox_purchase_accounts'")
    allow_config_keys(OLD_CONFIG_KEYS)
    op.drop_index("ix_subscriptions_store_current_period_end", table_name="subscriptions")
    op.drop_index(op.f("ix_subscriptions_product_id"), table_name="subscriptions")
    op.drop_index("ix_subscription_events_store_ref", table_name="subscription_events")
    op.drop_column("subscription_events", "ref")  # drops its CHECK too
