"""Audit entries by target, newest first, without page openings: a user page's Recent activity (2026-12-25)

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX = "ix_audit_logs_target_type_target_id_created_at"


def upgrade() -> None:
    op.create_index(
        INDEX,
        "audit_logs",
        ["target_type", "target_id", "created_at"],
        postgresql_where=sa.text("action <> 'user.view'"),
    )


def downgrade() -> None:
    op.drop_index(INDEX, table_name="audit_logs")
