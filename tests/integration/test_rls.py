"""Every table has row-level security (migration 0008): Supabase serves `public` to its `anon` and
`authenticated` roles, and a table without RLS would be readable by anyone with the public key the moment a
grant came back. A new table's migration must enable it too."""

import pytest
from sqlalchemy import text

from app.core.config import Settings
from app.db.session import create_engine

pytestmark = pytest.mark.integration

TABLES_WITHOUT_RLS = """
    SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND NOT c.relrowsecurity
    ORDER BY c.relname
"""
# A view runs with its owner's rights unless security_invoker is on, which would read past RLS.
OWNER_RIGHTS_VIEWS = """
    SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relkind IN ('v', 'm')
      AND NOT coalesce('security_invoker=true' = ANY (c.reloptions), false)
    ORDER BY c.relname
"""

PUBLIC_TABLE_COUNT = "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'"


async def test_every_table_has_row_level_security(migrated_db: None, settings: Settings) -> None:
    engine = create_engine(settings)
    try:
        async with engine.connect() as conn:
            tables_without_rls = (await conn.scalars(text(TABLES_WITHOUT_RLS))).all()
            owner_rights_views = (await conn.scalars(text(OWNER_RIGHTS_VIEWS))).all()
            table_count = await conn.scalar(
                text("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")
            )
    finally:
        await engine.dispose()

    assert tables_without_rls == []
    assert owner_rights_views == []
    assert table_count > 40  # the query really saw the schema (alembic_version included)
