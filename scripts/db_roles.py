"""The two database roles (BUILD_PLAN phase 11, docs/DEPLOY.md "Database roles"). Safe to run again.

- `workoutiq_owner` owns every table: only the migration task logs in as it.
- `workoutiq_app` is what the API and workers use: rows only. It may read, add, change and delete rows,
  except that on `audit_logs` it may only read, add and delete (the trigger still refuses any row younger than
  2 years) and on `alembic_version` only read. It owns nothing and can't create objects, so it can't drop
  or disable the audit log's triggers, TRUNCATE, or change the schema.
- `workoutiq_backup` only reads (Postgres' `pg_read_all_data`; no temporary tables): the weekly pg_dump logs
  in as it, so a backup task can never change or drop anything.

Two steps:

    uv run python -m scripts.db_roles create   # once per environment, as the RDS master user
    uv run python -m scripts.db_roles grant    # as the owner, after every `alembic upgrade head`

`create` reads DB_HOST, DB_PORT (5432), DB_NAME, DB_ADMIN_USER, DB_ADMIN_PASSWORD, DB_OWNER_PASSWORD,
DB_APP_PASSWORD and DB_BACKUP_PASSWORD, and checks the server's certificate and name against the RDS CA bundle
(PGSSLROOTCERT, in the image); `grant` reads DATABASE_URL (the owner's, as the migration task has it).
Passwords are sent as SCRAM verifiers, so the server (and its statement log) never sees them.
"""

import asyncio
import base64
import hashlib
import hmac
import os
import secrets
import sys

import asyncpg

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
    await admin.execute(f'GRANT CONNECT ON DATABASE "{database}" TO {name}')
    await admin.execute(f"GRANT pg_read_all_data TO {name}")
    # Every role may create temporary tables through PUBLIC; none of ours needs them, so the backup login
    # can't create anything. (It can still call lo_create: those functions belong to the RDS superuser, so
    # their EXECUTE can't be revoked there; docs/SECURITY.md.)
    await admin.execute(f'REVOKE TEMPORARY ON DATABASE "{database}" FROM PUBLIC')


async def create_roles(
    admin: asyncpg.Connection, owner_password: str, app_password: str, backup_password: str
) -> None:
    """As the admin login: the roles, and the owner's right to create the schema's objects (migration 0000
    installs trusted extensions, which needs CREATE on the database)."""
    database = await admin.fetchval("SELECT current_database()")
    await ensure_login_role(admin, OWNER, owner_password)
    await ensure_login_role(admin, APP, app_password)
    await ensure_backup_role(admin, backup_password)
    await admin.execute(f'GRANT CONNECT, CREATE ON DATABASE "{database}" TO {OWNER}')
    await admin.execute(f'GRANT CONNECT ON DATABASE "{database}" TO {APP}')
    await admin.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    await admin.execute(f"GRANT USAGE, CREATE ON SCHEMA public TO {OWNER}")
    await admin.execute(f"GRANT USAGE ON SCHEMA public TO {APP}")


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


async def grant() -> None:
    # The SQLAlchemy URL in libpq form: no driver name, and asyncpg's `ssl=` is libpq's `sslmode=`.
    dsn = os.environ["DATABASE_URL"].replace("+asyncpg", "", 1).replace("ssl=", "sslmode=")
    owner = await asyncpg.connect(dsn)
    try:
        await grant_app_role(owner)
    finally:
        await owner.close()


if __name__ == "__main__":
    step = sys.argv[1] if len(sys.argv) == 2 else ""
    if step not in ("create", "grant"):
        sys.exit("usage: python -m scripts.db_roles create|grant")
    asyncio.run(create() if step == "create" else grant())
    print(f"db_roles {step}: done")
