"""Drop the `admin_sign_in` configuration key: the user removed staff "Remember me" (2026-12-26).

Every staff sign-in lasts the fixed 12 h again (`ADMIN_REFRESH_TOKEN_TTL_HOURS`).

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-26
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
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
    op.execute("DELETE FROM configuration WHERE key = 'admin_sign_in'")
    set_config_keys(CONFIG_KEYS)


def downgrade() -> None:
    set_config_keys(f"{CONFIG_KEYS}, 'admin_sign_in'")
    # The saved value is gone; the old default (30 days) comes back.
    op.execute(
        """INSERT INTO configuration (key, value) VALUES ('admin_sign_in', '{"remember_days": 30}')"""
        " ON CONFLICT (key) DO NOTHING"
    )
