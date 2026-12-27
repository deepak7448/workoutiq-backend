"""Timeouts on every database and Redis connection, and a catalogue that still answers when its cache Redis is
down (security review, 2026-12-27)."""

from typing import Any

import pytest
from redis.asyncio import Redis
from sqlalchemy import text
from structlog.testing import capture_logs

from app.core.config import Settings
from app.db.session import JOB_STATEMENT_TIMEOUT_S, create_engine
from tests.conftest import Api

pytestmark = pytest.mark.integration

NOWHERE = "redis://127.0.0.1:1/0"


async def test_a_cache_outage_answers_from_the_database(catalog_api: Api) -> None:
    working = catalog_api.app.state.cache
    expected = await catalog_api.client.get("/api/v1/muscles?group=chest")
    catalog_api.app.state.cache = Redis.from_url(NOWHERE, socket_connect_timeout=0.2)
    try:
        with capture_logs() as logs:
            response = await catalog_api.client.get("/api/v1/muscles?group=chest")
    finally:
        await catalog_api.app.state.cache.aclose()
        catalog_api.app.state.cache = working

    assert response.status_code == 200
    assert response.json() == expected.json()
    warnings = [line for line in logs if line["event"] == "catalogue_cache_unavailable"]
    # The failed read; no write is tried. The error type only, never the key or the body.
    assert [set(line) for line in warnings] == [{"event", "log_level", "error_type"}]
    assert warnings[0]["error_type"] == "ConnectionError"


async def statement_timeout(engine: Any) -> str:
    async with engine.connect() as conn:
        return str(await conn.scalar(text("SHOW statement_timeout")))


async def test_the_api_engine_has_a_small_pool_and_short_timeouts(api: Api, settings: Settings) -> None:
    engine = api.app.state.engine

    assert await statement_timeout(engine) == "5s"
    pool = engine.pool
    assert (pool.size(), pool._max_overflow) == (settings.db_pool_size, settings.db_max_overflow)
    # A pooled connection keeps it after the pool's rollback on check-in.
    assert await statement_timeout(engine) == "5s"


async def test_job_engines_get_a_minute(migrated_db: None, settings: Settings) -> None:
    engine = create_engine(settings, statement_timeout_s=JOB_STATEMENT_TIMEOUT_S)
    try:
        assert await statement_timeout(engine) == "1min"
    finally:
        await engine.dispose()


async def test_the_redis_clients_time_out(api: Api) -> None:
    for client in (api.app.state.redis, api.app.state.cache):
        options = client.connection_pool.connection_kwargs
        assert (options["socket_timeout"], options["socket_connect_timeout"]) == (2, 2)
        assert options["health_check_interval"] == 30
