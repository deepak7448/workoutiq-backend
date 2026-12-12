"""Admin API fix round 1 (BUILD_PLAN phase 9, review 2026-12-11).

- `admin_edited_at` on the catalogue tables the admin edits: the seed's "an admin changed this row" flag.
  `updated_by` alone was that flag, but it turns NULL when the staff account is purged (ON DELETE SET NULL),
  and the seed would then overwrite the admin's edit (or bring back a row the admin deleted). Filled from
  `updated_at` where `updated_by` is set.
- `muscle_groups.archived_at`: deleting a group in the admin archives it, like every catalogue delete.
- `ix_user_reports_assigned_to`: deleting a staff account sets it to NULL.
- `audit_logs` is append-only in the database too: a trigger refuses UPDATE and DELETE.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | Sequence[str] | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EDITED_TABLES = (
    "exercises",
    "muscle_groups",
    "anatomical_muscles",
    "workout_plans",
    "nutrition_foods",
    "anatomy_models",
)


def upgrade() -> None:
    for table in EDITED_TABLES:
        op.add_column(table, sa.Column("admin_edited_at", sa.DateTime(timezone=True), nullable=True))
        # The table names are the constants above, never input.
        op.execute(f"UPDATE {table} SET admin_edited_at = updated_at WHERE updated_by IS NOT NULL")  # noqa: S608
    op.add_column("muscle_groups", sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(op.f("ix_user_reports_assigned_to"), "user_reports", ["assigned_to"], unique=False)
    op.execute(
        "CREATE FUNCTION audit_logs_append_only() RETURNS trigger LANGUAGE plpgsql AS $$"
        " BEGIN RAISE EXCEPTION 'audit_logs is append-only' USING ERRCODE = 'insufficient_privilege'; END $$"
    )
    op.execute(
        "CREATE TRIGGER audit_logs_append_only BEFORE UPDATE OR DELETE ON audit_logs"
        " FOR EACH ROW EXECUTE FUNCTION audit_logs_append_only()"
    )


def downgrade() -> None:
    """Archived (deleted) muscle groups come back visible: the column that hid them goes."""
    op.execute("DROP TRIGGER audit_logs_append_only ON audit_logs")
    op.execute("DROP FUNCTION audit_logs_append_only()")
    op.drop_index(op.f("ix_user_reports_assigned_to"), table_name="user_reports")
    op.drop_column("muscle_groups", "archived_at")
    for table in EDITED_TABLES:
        op.drop_column(table, "admin_edited_at")
