"""Configuration (user request 2026-12-10).

Renames `app_config` to `configuration` (rows kept) and limits `key` to the known keys (`ConfigKey`), text +
CHECK as DATA_MODEL "Enums" says. The keys are written out here: a migration must not import app code that
changes later.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KEYS = (
    "coach_enabled",
    "form_check_enabled",
    "maintenance_message",
    "min_app_version",
    "grievance_contact",
    "catalog_version",
    "client_names",
    "limits",
)


def upgrade() -> None:
    op.rename_table("app_config", "configuration")
    op.execute("ALTER TABLE configuration RENAME CONSTRAINT pk_app_config TO pk_configuration")
    # Refuse rather than delete a row the CHECK would reject: someone saved it, so a person decides.
    unknown = op.get_bind().scalars(
        sa.text("SELECT key FROM configuration WHERE key <> ALL(:keys) ORDER BY key"), {"keys": list(KEYS)}
    )
    if found := list(unknown):
        raise RuntimeError(f"configuration has keys outside ConfigKey: {found}. Remove or rename them first.")
    allowed = ", ".join(f"'{key}'" for key in KEYS)
    op.create_check_constraint("key", "configuration", f"key IN ({allowed})")


def downgrade() -> None:
    op.drop_constraint(op.f("ck_configuration_key"), "configuration", type_="check")
    op.execute("ALTER TABLE configuration RENAME CONSTRAINT pk_configuration TO pk_app_config")
    op.rename_table("configuration", "app_config")
