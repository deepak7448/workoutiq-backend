"""Admin 3D model versions (BUILD_PLAN phase 9 part 4): `anatomy_meshes.position`, the mesh's place in its
file, so a version's manifest keeps the file's order (the admin lists it that way and its upload check
reports missing names in that order). Existing rows are numbered by name; `make seed` then writes the
manifest's own order for seed versions.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | Sequence[str] | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("anatomy_meshes", sa.Column("position", sa.Integer(), nullable=True))
    op.execute(
        "UPDATE anatomy_meshes m SET position = n.position FROM ("
        " SELECT id, row_number() OVER (PARTITION BY model_id ORDER BY mesh_name) - 1 AS position"
        " FROM anatomy_meshes) n WHERE m.id = n.id"
    )
    op.alter_column("anatomy_meshes", "position", nullable=False)


def downgrade() -> None:
    """Loses each manifest's file order: upgrading again numbers the meshes by name, `make seed` restores
    the seed versions' order, and admin-uploaded versions keep name order (their files hold the real one)."""
    op.drop_column("anatomy_meshes", "position")
