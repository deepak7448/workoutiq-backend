from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from asgi_lifespan import LifespanManager
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.main import create_app
from app.seed.load import load_catalogue
from app.seed.read import SeedData, read_seed
from tests.fakes import FakeEmailClient

ALEMBIC_INI = Path(__file__).resolve().parent.parent / "alembic.ini"
# TRUNCATE … CASCADE from these empties every table of phase 1 (and, through users, some catalogue tables;
# `catalog_api` loads the catalogue again).
ROOT_TABLES = "users, audit_logs, app_config"

ClientFactory = Callable[[Settings], AbstractAsyncContextManager[AsyncClient]]


@pytest.fixture(scope="session")
def settings() -> Settings:
    """App settings pointed at the test database and Redis DB, never the dev ones."""
    base = get_settings()
    if not base.test_database_url or not base.test_redis_url:
        pytest.fail("Set TEST_DATABASE_URL and TEST_REDIS_URL (see .env.example)")
    return base.model_copy(
        update={"env": "test", "database_url": base.test_database_url, "redis_url": base.test_redis_url}
    )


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
        LifespanManager(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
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
    """The running app, its HTTP client, the fake email outbox and a way to look into the database."""

    app: FastAPI
    client: AsyncClient
    outbox: FakeEmailClient

    def db(self) -> AsyncSession:
        session: AsyncSession = self.app.state.sessionmaker()
        return session


@pytest.fixture
async def api(migrated_db: None, settings: Settings) -> AsyncIterator[Api]:
    """A clean database and Redis DB per test; email goes to an in-memory outbox, never the queue."""
    async with running_app(settings) as (app, client):
        async with app.state.engine.begin() as conn:
            await conn.execute(text(f"TRUNCATE {ROOT_TABLES} CASCADE"))
        await app.state.redis.flushdb()
        outbox = FakeEmailClient()
        app.state.email = outbox
        yield Api(app=app, client=client, outbox=outbox)


@pytest.fixture(scope="session")
def seed_data(settings: Settings) -> SeedData:
    return read_seed(settings.seed_data_dir)


@pytest.fixture
async def catalog_api(api: Api, seed_data: SeedData) -> Api:
    """`api` with the catalogue loaded from fitzone-design/data, read in place."""
    async with api.app.state.engine.begin() as conn:
        await load_catalogue(conn, seed_data)
    return api
