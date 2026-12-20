"""The person's changes to the meal plans and their own meals, with their settings.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-20 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "user_settings",
        sa.Column("meal_plans", postgresql.JSONB(), server_default="{}", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_user_settings_meal_plans"), "user_settings", "jsonb_typeof(meal_plans) = 'object'"
    )


def downgrade() -> None:
    op.drop_column("user_settings", "meal_plans")
