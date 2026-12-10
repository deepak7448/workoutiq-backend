"""Postgres extensions the later tables rely on.

pgcrypto: gen_random_uuid() · citext: case-insensitive emails · pg_trgm: fuzzy search ·
btree_gist: exclusion constraints. All four are "trusted" extensions, so the database owner can
create them without superuser rights (managed databases included).

Revision ID: 0000
Revises:
Create Date: 2026-12-10
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0000"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EXTENSIONS = ("pgcrypto", "citext", "pg_trgm", "btree_gist")


def upgrade() -> None:
    for name in EXTENSIONS:
        op.execute(f"CREATE EXTENSION IF NOT EXISTS {name}")


def downgrade() -> None:
    for name in reversed(EXTENSIONS):
        op.execute(f"DROP EXTENSION IF EXISTS {name}")
