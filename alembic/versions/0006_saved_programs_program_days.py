"""Saved programs and the days the person trains a program on, with their settings.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-20 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "user_settings",
        sa.Column("saved_programs", postgresql.ARRAY(sa.Text()), server_default="{}", nullable=False),
    )
    op.add_column(
        "user_settings",
        sa.Column("program_days", postgresql.JSONB(), server_default="{}", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_user_settings_saved_programs"), "user_settings", "cardinality(saved_programs) <= 200"
    )
    op.create_check_constraint(
        op.f("ck_user_settings_program_days"), "user_settings", "jsonb_typeof(program_days) = 'object'"
    )


def downgrade() -> None:
    op.drop_column("user_settings", "program_days")
    op.drop_column("user_settings", "saved_programs")
