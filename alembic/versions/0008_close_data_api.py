"""Close Supabase's Data API: row-level security on every table, no rights for `anon` and `authenticated`.

Supabase serves every table in `public` over its REST and GraphQL API as the roles `anon` (anyone with the
public anon key) and `authenticated`, and grants them ALL by default. workoutIQ never uses that API, so:

- every table gets ROW LEVEL SECURITY with no policies: a role that isn't the owner and hasn't BYPASSRLS
  sees no rows, even if a grant comes back. The owner (migrations) is not subject to it (no FORCE), and the
  server's own logins get BYPASSRLS (`scripts/db_roles.py`). Owner-only access stays the repositories' job;
- views run with the caller's rights (`security_invoker`), so a view can't read past those rules;
- `anon` and `authenticated` lose every right on today's tables, sequences and functions, and on the ones
  the owner creates later. Those statements run only where the roles exist (Supabase); local and test
  Postgres have none.

A later migration that adds a table must enable RLS on it (tests/integration/test_rls.py fails otherwise).

Downgrade turns RLS and `security_invoker` off again but gives `anon` and `authenticated` nothing back:
opening the tables to the public API must never happen as a side effect of a roll-back.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-27
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def for_each_table_and_view(table_sql: str, view_sql: str) -> None:
    """Runs `table_sql` on every table in `public` (alembic_version too) and `view_sql` on every view, as
    the catalogue lists them now; %I is the name."""
    # Our own constant statements; the names are quoted by format(%I).
    op.execute(
        f"""
        DO $$
        DECLARE name text;
        BEGIN
            FOR name IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
                EXECUTE format('{table_sql}', name);
            END LOOP;
            FOR name IN SELECT viewname FROM pg_views WHERE schemaname = 'public' LOOP
                EXECUTE format('{view_sql}', name);
            END LOOP;
        END $$
        """  # noqa: S608
    )


def upgrade() -> None:
    for_each_table_and_view(
        "ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY",
        "ALTER VIEW public.%I SET (security_invoker = true)",
    )
    # ALTER DEFAULT PRIVILEGES covers what this role (the owner) creates later.
    op.execute(
        """
        DO $$
        DECLARE api_role text;
        DECLARE statement text;
        BEGIN
            FOREACH api_role IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                CONTINUE WHEN NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = api_role);
                FOREACH statement IN ARRAY ARRAY[
                    'REVOKE ALL ON ALL TABLES IN SCHEMA public FROM %I',
                    'REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM %I',
                    'REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM %I',
                    'ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM %I',
                    'ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM %I',
                    'ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON FUNCTIONS FROM %I'
                ] LOOP
                    EXECUTE format(statement, api_role);
                END LOOP;
            END LOOP;
        END $$
        """
    )


def downgrade() -> None:
    for_each_table_and_view(
        "ALTER TABLE public.%I DISABLE ROW LEVEL SECURITY",
        "ALTER VIEW public.%I RESET (security_invoker)",
    )
