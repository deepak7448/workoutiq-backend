"""The database role split (scripts/db_roles.py, BUILD_PLAN phase 11): the API and workers run as a role that
owns nothing. Every normal path works as that role, and it can't lift the audit log's protection.

Needs a test database login that may create roles (CI's Postgres service user can); skipped otherwise."""

import uuid
from collections.abc import AsyncIterator
from datetime import timedelta

import asyncpg
import pytest
from sqlalchemy import func, make_url, select, text

from app.core.config import Settings
from app.models.auth import AuditLog
from app.worker.jobs.purge import purge_expired
from scripts.db_roles import ensure_app_login, ensure_backup_role, ensure_login_role, grant_app_role
from tests.conftest import Api, running_app
from tests.fakes import FakeAppStore, FakeEmailClient, FakeGoogle, FakePlayBilling, MemoryStorage, RecordingAI
from tests.helpers import bearer, sign_up
from tests.integration.test_account_deletion import delete_me, rows_holding, run_purge
from tests.integration.test_export import ask, build, log_everything
from tests.integration.test_retention import OVER_2_YEARS, audit_row, worker_ctx

pytestmark = pytest.mark.integration

APP_ROLE = "workoutiq_app_test"
APP_PASSWORD = "test-only-app-role-password"
CAN_CREATE_ROLES = "SELECT rolsuper OR rolcreaterole FROM pg_roles WHERE rolname = current_user"


def login_url(
    url: str, driver: str | None = None, username: str | None = None, password: str | None = None
) -> str:
    """The test database's URL, changed where given; `driver="postgresql"` is the form asyncpg takes."""
    changed = make_url(url).set(drivername=driver, username=username, password=password)
    return changed.render_as_string(hide_password=False)


@pytest.fixture
async def app_role_api(catalog_api: Api, settings: Settings) -> AsyncIterator[Api]:
    """The app (catalogue loaded, database clean) running as the app role, with the same fakes as `api`."""
    owner = await asyncpg.connect(login_url(settings.database_url, driver="postgresql"))
    # Checked before `try`: a skip must not run the clean-up below for a role that was never made.
    if not await owner.fetchval(CAN_CREATE_ROLES):
        await owner.close()
        pytest.skip("this test database login can't create roles (CI's can)")
    try:
        await ensure_app_login(owner, APP_PASSWORD, APP_ROLE)
        await grant_app_role(owner, APP_ROLE)
        app_url = login_url(settings.database_url, username=APP_ROLE, password=APP_PASSWORD)
        async with running_app(settings.model_copy(update={"database_url": app_url})) as (app, client):
            app.state.email = outbox = FakeEmailClient()
            app.state.storage = storage = MemoryStorage()
            app.state.ai = RecordingAI()
            app.state.play_billing = play = FakePlayBilling()
            app.state.app_store = app_store = FakeAppStore()
            app.state.google_id = google = FakeGoogle()
            yield Api(
                app=app,
                client=client,
                outbox=outbox,
                storage=storage,
                play=play,
                app_store=app_store,
                google=google,
            )
    finally:
        await owner.execute(f"DROP OWNED BY {APP_ROLE}")  # its grants; it owns nothing else
        await owner.execute(f"DROP ROLE IF EXISTS {APP_ROLE}")
        await owner.close()


@pytest.fixture
async def as_app_role(app_role_api: Api, settings: Settings) -> AsyncIterator[asyncpg.Connection]:
    """A plain connection as the app role, with one young audit row in the table."""
    async with app_role_api.db() as session:
        session.add(audit_row(timedelta(days=1)))
        await session.commit()
    url = login_url(settings.database_url, driver="postgresql", username=APP_ROLE, password=APP_PASSWORD)
    conn = await asyncpg.connect(url)
    yield conn
    await conn.close()


async def test_the_app_role_runs_the_normal_paths(app_role_api: Api) -> None:
    """Sign-up, sync, catalogue, export, account deletion and its purge, all as the role that owns nothing."""
    api = app_role_api
    async with api.db() as session:
        assert await session.scalar(text("SELECT current_user")) == APP_ROLE
    signed_up = await sign_up(api, "asha@example.com")
    asha, asha_id = bearer(signed_up["tokens"]), uuid.UUID(signed_up["user"]["id"])
    await log_everything(api, asha, "Asha")
    assert (await api.client.get("/api/v1/exercises", headers=asha)).status_code == 200
    await build(api, (await ask(api, asha)).json()["id"])

    assert (await delete_me(api, asha)).status_code == 202
    await run_purge(api, asha_id)

    assert await rows_holding(api, asha_id) == {}


async def test_the_nightly_purge_deletes_old_audit_rows_as_the_app_role(app_role_api: Api) -> None:
    async with app_role_api.db() as session:
        session.add(audit_row(OVER_2_YEARS))
        await session.commit()

    await purge_expired(worker_ctx(app_role_api))

    async with app_role_api.db() as session:
        assert await session.scalar(select(func.count()).select_from(AuditLog)) == 0


@pytest.mark.parametrize(
    "statement",
    [
        "ALTER TABLE audit_logs DISABLE TRIGGER audit_logs_no_truncate",
        "ALTER TABLE audit_logs DISABLE TRIGGER ALL",
        "DROP TRIGGER audit_logs_no_truncate ON audit_logs",
        "TRUNCATE audit_logs",
        "UPDATE audit_logs SET action = 'changed'",
        "DELETE FROM audit_logs",  # allowed by the grant, refused by the trigger: the row is 1 day old
        "ALTER TABLE audit_logs OWNER TO workoutiq_app_test",
        "CREATE TABLE sneaky (id int)",
        "UPDATE alembic_version SET version_num = '0000'",
    ],
)
async def test_the_app_role_cant_lift_the_audit_logs_protection(
    as_app_role: asyncpg.Connection, statement: str
) -> None:
    with pytest.raises(asyncpg.InsufficientPrivilegeError):
        await as_app_role.execute(statement)

    assert await as_app_role.fetchval("SELECT count(*) FROM audit_logs") == 1


BACKUP_ROLE = "workoutiq_backup_test"


async def test_the_backup_role_reads_everything_and_changes_nothing(
    app_role_api: Api, settings: Settings
) -> None:
    """The weekly pg_dump's login (pg_read_all_data): a backup task can't change or drop anything."""
    await sign_up(app_role_api, "asha@example.com")
    admin = await asyncpg.connect(login_url(settings.database_url, driver="postgresql"))
    await ensure_backup_role(admin, APP_PASSWORD, BACKUP_ROLE)
    url = login_url(settings.database_url, driver="postgresql", username=BACKUP_ROLE, password=APP_PASSWORD)
    backup = await asyncpg.connect(url)
    try:
        assert await backup.fetchval("SELECT count(*) FROM users") == 1
        assert await backup.fetchval("SELECT count(*) FROM audit_logs") >= 0
        for statement in (
            "UPDATE users SET status = 'suspended'",
            "DELETE FROM refresh_tokens",
            "TRUNCATE audit_logs",
            "DROP TABLE users",
            "CREATE TABLE sneaky (id int)",
            "CREATE TEMPORARY TABLE sneaky (id int)",
        ):
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await backup.execute(statement)
    finally:
        await backup.close()
        await admin.execute(f"DROP OWNED BY {BACKUP_ROLE}")
        await admin.execute(f"DROP ROLE {BACKUP_ROLE}")
        await admin.close()


API_ROLE = "workoutiq_api_role_test"


async def test_row_security_shuts_out_a_role_with_rights_but_no_bypass(
    app_role_api: Api, settings: Settings
) -> None:
    """Supabase's `anon` with its default grants back (migration 0008): it still sees and adds no rows."""
    await sign_up(app_role_api, "asha@example.com")
    owner = await asyncpg.connect(login_url(settings.database_url, driver="postgresql"))
    await ensure_login_role(owner, API_ROLE, APP_PASSWORD)
    await owner.execute(f"GRANT ALL ON ALL TABLES IN SCHEMA public TO {API_ROLE}")
    await owner.execute(f"GRANT USAGE ON SCHEMA public TO {API_ROLE}")
    url = login_url(settings.database_url, driver="postgresql", username=API_ROLE, password=APP_PASSWORD)
    api_role = await asyncpg.connect(url)
    try:
        assert await api_role.fetchval("SELECT count(*) FROM users") == 0
        assert await api_role.fetchval("SELECT count(*) FROM workout_history") == 0
        with pytest.raises(asyncpg.InsufficientPrivilegeError, match="row-level security"):
            await api_role.execute("INSERT INTO configuration (key, value) VALUES ('limits', '{}')")
    finally:
        await api_role.close()
        await owner.execute(f"DROP OWNED BY {API_ROLE}")
        await owner.execute(f"DROP ROLE {API_ROLE}")
        await owner.close()
