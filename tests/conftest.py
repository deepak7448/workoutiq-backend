import socket
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest
from aiosmtpd.controller import Controller
from alembic import command
from alembic.config import Config
from asgi_lifespan import LifespanManager
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.main import create_app
from app.seed.load import load_catalogue, load_store_product_ids
from app.seed.read import SeedData, read_seed
from tests.fakes import (
    FakeAppStore,
    FakeEmailClient,
    FakeGoogle,
    FakePlayBilling,
    LocalSmtpInbox,
    MemoryStorage,
    RecordingAI,
)
from tests.settings import SuiteSettings

ALEMBIC_INI = Path(__file__).resolve().parent.parent / "alembic.ini"
# Empties every table of phase 1 but leaves the catalogue: users are deleted row by row (their rows cascade,
# catalogue rows they edited get `updated_by` NULL), where TRUNCATE users CASCADE would empty the catalogue
# too. The catalogue version stays, like the catalogue. Admin edit flags are cleared so the next
# `catalog_api` puts edited and archived seed rows back.
CLEAN_PHASE_1 = (
    *(
        f"UPDATE {table} SET admin_edited_at = NULL WHERE admin_edited_at IS NOT NULL"  # noqa: S608 fixed names
        for table in (
            "exercises",
            "muscle_groups",
            "anatomical_muscles",
            "workout_plans",
            "nutrition_foods",
        )
    ),
    # The table refuses TRUNCATE (migration 0001); the owner can lift that for the test reset only.
    "ALTER TABLE audit_logs DISABLE TRIGGER audit_logs_no_truncate",
    "TRUNCATE audit_logs",
    "ALTER TABLE audit_logs ENABLE TRIGGER audit_logs_no_truncate",
    "TRUNCATE coach_spend_monthly",  # no owner, so deleting users leaves it
    "TRUNCATE subscription_events",  # notifications about purchases no account verified have no owner either
    "TRUNCATE user_reports",  # a reporter's deletion keeps the report
    "TRUNCATE deletion_log",  # no owner: it outlives the account on purpose (restores re-apply it)
    "DELETE FROM configuration WHERE key <> 'catalog_version'",
    "DELETE FROM users",
)

ClientFactory = Callable[[Settings], AbstractAsyncContextManager[AsyncClient]]


@pytest.fixture(scope="session")
def settings() -> Settings:
    """App settings pointed at the test database and Redis DB, never the dev ones."""
    suite = SuiteSettings()
    return get_settings().model_copy(
        update={
            "env": "test",
            "database_url": suite.database_url,
            "redis_url": suite.redis_url,
            "cache_redis_url": suite.cache_redis_url,
            # Tests use MemoryStorage, but the app still builds its S3 client at startup. Without keys,
            # botocore looks for credentials on the network (the cloud metadata service: about 2 s per app
            # start, and a network call); a local endpoint and test keys keep it offline.
            "s3_endpoint_url": suite.s3_endpoint_url or "http://127.0.0.1:9",
            "s3_access_key_id": "test-only-key",
            "s3_secret_access_key": SecretStr("test-only-secret"),
            # The coach uses FakeAI: a key in .env must never make a test call the provider.
            "ai_api_key": None,
            # Not the hosts of a developer's .env (`*` there would switch the Host check off).
            "allowed_hosts": ["localhost", "127.0.0.1", "testserver"],
            "google_client_id": None,
            "google_client_secret": None,
            "google_redirect_url": None,
        }
    )


@dataclass
class LocalSmtp:
    inbox: LocalSmtpInbox
    settings: Settings  # the test settings, sending to this server


@pytest.fixture
def local_smtp(settings: Settings) -> Iterator[LocalSmtp]:
    """A real SMTP server on localhost (aiosmtpd), so the real SMTP client is tested without the network."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    inbox = LocalSmtpInbox()
    controller = Controller(inbox, hostname="127.0.0.1", port=port)
    controller.start()
    smtp_settings = settings.model_copy(
        update={
            "email_backend": "smtp",
            "smtp_host": "127.0.0.1",
            "smtp_port": port,
            "smtp_from": "workoutIQ <no-reply@example.com>",
            "smtp_security": "none",
            "smtp_timeout_s": 0.5,
        }
    )
    yield LocalSmtp(inbox, smtp_settings)
    controller.stop()


@pytest.fixture(autouse=True)
def no_response_floor(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """The no-hint endpoints wait 0.3 s; only the tests marked `timing` need that, the rest run faster."""
    if request.node.get_closest_marker("timing") is None:
        monkeypatch.setattr("app.services.otp.NO_HINT_MIN_RESPONSE_S", 0)


@pytest.fixture(scope="session")
def migrated_db(settings: Settings) -> None:
    config = Config(str(ALEMBIC_INI))
    config.attributes["database_url"] = settings.database_url
    command.upgrade(config, "head")


@asynccontextmanager
async def running_app(app_settings: Settings) -> AsyncIterator[tuple[FastAPI, AsyncClient]]:
    app = create_app(app_settings)
    async with (
        # The default 5 s start-up timeout fails tests when this shared machine is busy.
        LifespanManager(app, startup_timeout=30),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client,
    ):
        yield app, client


@pytest.fixture
def make_client(migrated_db: None) -> ClientFactory:
    """`async with make_client(settings) as client:` runs the app (with lifespan) for one test."""

    @asynccontextmanager
    async def client_for(app_settings: Settings) -> AsyncIterator[AsyncClient]:
        async with running_app(app_settings) as (_, client):
            yield client

    return client_for


@dataclass
class Api:
    """The running app, its HTTP client, the fake email outbox, storage and stores, and a way to look into
    the database."""

    app: FastAPI
    client: AsyncClient
    outbox: FakeEmailClient
    storage: MemoryStorage
    play: FakePlayBilling
    app_store: FakeAppStore
    google: FakeGoogle

    def db(self) -> AsyncSession:
        session: AsyncSession = self.app.state.sessionmaker()
        return session


@pytest.fixture
async def api(migrated_db: None, settings: Settings) -> AsyncIterator[Api]:
    """A clean database and Redis DB per test; email goes to an in-memory outbox, never the queue, and
    files to in-memory storage."""
    async with running_app(settings) as (app, client):
        async with app.state.engine.begin() as conn:
            for statement in CLEAN_PHASE_1:
                await conn.execute(text(statement))
        await app.state.redis.flushdb()
        await app.state.cache.flushdb()
        outbox = FakeEmailClient()
        app.state.email = outbox
        storage = MemoryStorage()
        app.state.storage = storage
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


@pytest.fixture(scope="session")
def seed_data(settings: Settings) -> SeedData:
    return read_seed(settings.seed_data_dir)


# The stores' product ids a test deployment would have in PLAY_PRODUCT_IDS / APPSTORE_PRODUCT_IDS.
PLAY_PRODUCT_IDS = {"monthly": "premium_monthly", "yearly": "premium_yearly"}
APPSTORE_PRODUCT_IDS = {"monthly": "com.example.workoutiq.monthly", "yearly": "com.example.workoutiq.yearly"}


@pytest.fixture
async def store_api(catalog_api: Api) -> Api:
    """`catalog_api` with the stores' product ids set, as `make seed` sets them from env."""
    async with catalog_api.app.state.engine.begin() as conn:
        await load_store_product_ids(conn, PLAY_PRODUCT_IDS, APPSTORE_PRODUCT_IDS)
    return catalog_api


@pytest.fixture
async def catalog_api(api: Api, seed_data: SeedData) -> Api:
    """`api` with the catalogue loaded from seed_data/. The catalogue survives between
    tests, so this is a quick no-op unless the last test changed it (then it is put back)."""
    async with api.app.state.engine.begin() as conn:
        await load_catalogue(conn, seed_data)
    return api
