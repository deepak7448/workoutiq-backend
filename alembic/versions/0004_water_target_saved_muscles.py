"""The person's own water target and the muscles they saved, with their settings.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-19 21:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("user_settings", sa.Column("water_target_glasses", sa.SmallInteger(), nullable=True))
    op.add_column(
        "user_settings",
        sa.Column("saved_muscles", postgresql.ARRAY(sa.Text()), server_default="{}", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_user_settings_water_target_glasses"),
        "user_settings",
        "water_target_glasses BETWEEN 1 AND 60",
    )
    op.create_check_constraint(
        op.f("ck_user_settings_saved_muscles"), "user_settings", "cardinality(saved_muscles) <= 200"
    )


def downgrade() -> None:
    op.drop_column("user_settings", "saved_muscles")
    op.drop_column("user_settings", "water_target_glasses")
