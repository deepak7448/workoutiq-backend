"""Notification preferences (BUILD_PLAN phase 7, DECISIONS D-3 = A: preferences only, no push).

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | Sequence[str] | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "notification_preferences",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("reminder_time", sa.Time(), nullable=False),
        sa.Column("workout_reminders", sa.Boolean(), nullable=False),
        sa.Column("scheduled_workouts", sa.Boolean(), nullable=False),
        sa.Column("hydration_reminders", sa.Boolean(), nullable=False),
        sa.Column("workout_completion", sa.Boolean(), nullable=False),
        sa.Column("progress_reports", sa.Boolean(), nullable=False),
        sa.Column("personal_records", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_notification_preferences_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_notification_preferences")),
    )


def downgrade() -> None:
    op.drop_table("notification_preferences")
