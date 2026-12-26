"""The `admin_sign_in` configuration key: how long a staff sign-in with "Remember me" lasts (2026-12-26).

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-26
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CONFIG_KEYS = (
    "'coach_enabled', 'form_check_enabled', 'maintenance_message', 'min_app_version', "
    "'grievance_contact', 'catalog_version', 'client_names', 'limits', 'image_sizes', 'plans', "
    "'uploads', 'coach', 'sandbox_purchase_accounts', 'retention', 'own_items'"
)


def set_config_keys(keys: str) -> None:
    op.drop_constraint(op.f("ck_configuration_key"), "configuration", type_="check")
    op.create_check_constraint("key", "configuration", f"key IN ({keys})")


def upgrade() -> None:
    set_config_keys(f"{CONFIG_KEYS}, 'admin_sign_in'")


def downgrade() -> None:
    op.execute("DELETE FROM configuration WHERE key = 'admin_sign_in'")
    set_config_keys(CONFIG_KEYS)
