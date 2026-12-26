"""Admin notifications' read state (2026-12-25).

The top bar's bell shows what is newer than the staff member's `notifications_seen_at` as unread; the
notifications themselves are read from existing rows (new reports, checked video uploads). On `user_roles`,
which only staff have, so it goes with the account.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-25 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("user_roles", sa.Column("notifications_seen_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("user_roles", "notifications_seen_at")
