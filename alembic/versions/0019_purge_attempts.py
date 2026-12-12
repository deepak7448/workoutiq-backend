"""deletion_log.purge_attempts (BUILD_PLAN phase 10, fix round 2).

The daily sweep takes unfinished purges fewest attempts first, so an account whose purge keeps failing no
longer fills every night's batch ahead of newer ones. The sweep's index follows the new order.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-12
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0019"
down_revision: str | Sequence[str] | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UNPURGED = sa.text("purged_at IS NULL")


def upgrade() -> None:
    op.add_column(
        "deletion_log", sa.Column("purge_attempts", sa.Integer(), server_default="0", nullable=False)
    )
    op.drop_index("ix_deletion_log_requested_at", table_name="deletion_log", postgresql_where=UNPURGED)
    op.create_index(
        "ix_deletion_log_unpurged",
        "deletion_log",
        ["purge_attempts", "requested_at"],
        postgresql_where=UNPURGED,
    )


def downgrade() -> None:
    op.drop_index("ix_deletion_log_unpurged", table_name="deletion_log", postgresql_where=UNPURGED)
    op.create_index(
        "ix_deletion_log_requested_at", "deletion_log", ["requested_at"], postgresql_where=UNPURGED
    )
    op.drop_column("deletion_log", "purge_attempts")
