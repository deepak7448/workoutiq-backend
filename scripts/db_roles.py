"""The database roles (BUILD_PLAN phase 11, docs/DEPLOY.md "Database roles", README "Least-privilege database
login"). Safe to run again.

- `workoutiq_owner` owns every table: only the migration task logs in as it.
- `workoutiq_app` is what the API and workers use: rows only. It may read, add, change and delete rows,
  except that on `audit_logs` it may only read, add and delete (the trigger still refuses any row younger than
  2 years) and on `alembic_version` only read. It owns nothing and can't create objects, so it can't drop
  or disable the audit log's triggers, TRUNCATE, or change the schema. It has BYPASSRLS: every table has
  row-level security with no policies (migration 0008) to shut out Supabase's public `anon` and
  `authenticated` roles, not our server; owner-only access is checked in the repositories.
- `workoutiq_backup` only reads (Postgres' `pg_read_all_data`, BYPASSRLS so pg_dump sees every row; no
  temporary tables): the weekly pg_dump logs in as it, so a backup task can never change or drop anything.

On AWS, two steps:

    uv run python -m scripts.db_roles create   # once per environment, as the RDS master user
    uv run python -m scripts.db_roles grant    # as the owner, after every `alembic upgrade head`

On Supabase the tables stay owned by `postgres`, which runs the migrations; one step, again safe to repeat,
makes `workoutiq_app` and its rights (DATABASE_URL = the `postgres` URL, DB_APP_PASSWORD = the new password):

    uv run python -m scripts.db_roles supabase

`create` reads DB_HOST, DB_PORT (5432), DB_NAME, DB_ADMIN_USER, DB_ADMIN_PASSWORD, DB_OWNER_PASSWORD,
DB_APP_PASSWORD and DB_BACKUP_PASSWORD, and checks the server's certificate and name against the RDS CA bundle
(PGSSLROOTCERT, in the image); `grant` and `supabase` read DATABASE_URL (the owner's) and, if set,
DATABASE_SSL_ROOT_CERT (verify-full, as the server does).
Passwords are sent as SCRAM verifiers, so the server (and its statement log) never sees them.
"""

import asyncio
import base64
import hashlib
import hmac
import os
import secrets
import sys
from pathlib import Path

import asyncpg

from app.db.session import tls_connect_args

OWNER = "workoutiq_owner"
APP = "workoutiq_app"
BACKUP = "workoutiq_backup"
SCRAM_ITERATIONS = 4096  # Postgres' own default


def scram_verifier(password: str) -> str:
    """The SCRAM-SHA-256 verifier Postgres stores (RFC 5803), as psql's \\password builds it."""
    salt = secrets.token_bytes(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, SCRAM_ITERATIONS)
    stored_key = hashlib.sha256(hmac.digest(salted, b"Client Key", "sha256")).digest()
    server_key = hmac.digest(salted, b"Server Key", "sha256")

    def b64(data: bytes) -> str:
        return base64.b64encode(data).decode()

    return f"SCRAM-SHA-256${SCRAM_ITERATIONS}:{b64(salt)}${b64(stored_key)}:{b64(server_key)}"


async def ensure_login_role(conn: asyncpg.Connection, name: str, password: str) -> None:
    exists = await conn.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", name)
    verb = "ALTER" if exists else "CREATE"
    # The verifier is base64 and `$:` only, so it is safe inside quotes; role names are our constants. A new
    # role has no other rights: NOSUPERUSER, NOCREATEDB and NOCREATEROLE are the defaults (and on RDS only a
    # superuser may name them in ALTER ROLE).
    await conn.execute(f"{verb} ROLE {name} LOGIN PASSWORD '{scram_verifier(password)}'")


async def ensure_backup_role(admin: asyncpg.Connection, password: str, name: str = BACKUP) -> None:
    """A login that reads every table and can change nothing (Postgres 14+ `pg_read_all_data`)."""
    database = await admin.fetchval("SELECT current_database()")
    await ensure_login_role(admin, name, password)
    # pg_read_all_data doesn't pass row-level security; without this pg_dump would stop at the first table.
    await admin.execute(f"ALTER ROLE {name} BYPASSRLS")
    await admin.execute(f'GRANT CONNECT ON DATABASE "{database}" TO {name}')
    await admin.execute(f"GRANT pg_read_all_data TO {name}")
    # Every role may create temporary tables through PUBLIC; none of ours needs them, so the backup login
    # can't create anything. (It can still call lo_create: those functions belong to the RDS superuser, so
    # their EXECUTE can't be revoked there; docs/SECURITY.md.)
    await admin.execute(f'REVOKE TEMPORARY ON DATABASE "{database}" FROM PUBLIC')


async def ensure_app_login(admin: asyncpg.Connection, password: str, name: str = APP) -> None:
    """The app's login: it may connect and use the schema, never create anything in it."""
    database = await admin.fetchval("SELECT current_database()")
    await ensure_login_role(admin, name, password)
    # Row-level security (migration 0008) is there for Supabase's public API roles; our server passes it.
    await admin.execute(f"ALTER ROLE {name} BYPASSRLS")
    await admin.execute(f'GRANT CONNECT ON DATABASE "{database}" TO {name}')
    await admin.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    await admin.execute(f"GRANT USAGE ON SCHEMA public TO {name}")


async def create_roles(
    admin: asyncpg.Connection, owner_password: str, app_password: str, backup_password: str
) -> None:
    """As the admin login: the roles, and the owner's right to create the schema's objects (migration 0001
    installs trusted extensions, which needs CREATE on the database)."""
    database = await admin.fetchval("SELECT current_database()")
    await ensure_login_role(admin, OWNER, owner_password)
    await ensure_app_login(admin, app_password)
    await ensure_backup_role(admin, backup_password)
    await admin.execute(f'GRANT CONNECT, CREATE ON DATABASE "{database}" TO {OWNER}')
    await admin.execute(f"GRANT USAGE, CREATE ON SCHEMA public TO {OWNER}")


async def grant_app_role(owner: asyncpg.Connection, app: str = APP) -> None:
    """As the owner: the app's rights on today's tables and, by default, on every table a later migration
    adds."""
    for statement in (
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {app}",
        f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {app}",
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {app}",
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO {app}",
        # The nightly purge deletes audit rows over 2 years old; nothing ever changes one.
        f"REVOKE UPDATE, TRUNCATE, REFERENCES, TRIGGER ON audit_logs FROM {app}",
        f"REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON alembic_version FROM {app}",
    ):
        await owner.execute(statement)


async def create() -> None:
    env = os.environ
    admin = await asyncpg.connect(
        host=env["DB_HOST"],
        port=int(env.get("DB_PORT", "5432")),
        database=env["DB_NAME"],
        user=env["DB_ADMIN_USER"],
        password=env["DB_ADMIN_PASSWORD"],
        ssl="verify-full",
    )
    try:
        await create_roles(admin, env["DB_OWNER_PASSWORD"], env["DB_APP_PASSWORD"], env["DB_BACKUP_PASSWORD"])
    finally:
        await admin.close()


async def connect_as_owner() -> asyncpg.Connection:
    # The SQLAlchemy URL in libpq form: no driver name, and asyncpg's `ssl=` is libpq's `sslmode=`.
    dsn = os.environ["DATABASE_URL"].replace("+asyncpg", "", 1).replace("ssl=", "sslmode=")
    root_cert = os.environ.get("DATABASE_SSL_ROOT_CERT")
    return await asyncpg.connect(dsn, **tls_connect_args(Path(root_cert) if root_cert else None))


async def grant() -> None:
    owner = await connect_as_owner()
    try:
        await grant_app_role(owner)
    finally:
        await owner.close()


async def supabase() -> None:
    owner = await connect_as_owner()
    try:
        async with owner.transaction():
            await ensure_app_login(owner, os.environ["DB_APP_PASSWORD"])
            await grant_app_role(owner)
    finally:
        await owner.close()


STEPS = {"create": create, "grant": grant, "supabase": supabase}

if __name__ == "__main__":
    step = sys.argv[1] if len(sys.argv) == 2 else ""
    if step not in STEPS:
        sys.exit("usage: python -m scripts.db_roles create|grant|supabase")
    asyncio.run(STEPS[step]())
    print(f"db_roles {step}: done")
