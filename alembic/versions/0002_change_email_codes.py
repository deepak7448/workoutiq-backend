"""Email codes for changing the sign-in email.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-18 19:30:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NAME = "ck_email_codes_purpose"


def upgrade() -> None:
    op.drop_constraint(op.f(NAME), "email_codes", type_="check")
    op.create_check_constraint(
        op.f(NAME), "email_codes", "purpose IN ('verify_email', 'reset_password', 'change_email')"
    )


def downgrade() -> None:
    op.execute("DELETE FROM email_codes WHERE purpose = 'change_email'")
    op.drop_constraint(op.f(NAME), "email_codes", type_="check")
    op.create_check_constraint(op.f(NAME), "email_codes", "purpose IN ('verify_email', 'reset_password')")
