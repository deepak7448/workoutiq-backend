"""The moving-window limits (app/services/rate_limit.py, the `limits` package) against a real Redis."""

import asyncio

import pytest
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.errors import AppError
from app.services import rate_limit
from tests.conftest import Api

pytestmark = pytest.mark.integration


async def test_a_parallel_burst_allows_exactly_the_limit(api: Api) -> None:
    redis = api.app.state.redis

    waits = await asyncio.gather(*(rate_limit.retry_after(redis, "burst:1.2.3.4", 10, 60) for _ in range(40)))

    assert waits.count(0) == 10
    assert all(1 <= wait <= 60 for wait in waits if wait)
    assert await redis.llen("rlw:burst:1.2.3.4") == 10  # refused hits aren't recorded


async def test_enforce_raises_429_with_retry_after(api: Api) -> None:
    redis = api.app.state.redis
    await rate_limit.enforce(redis, "once:x", 1, 30)

    with pytest.raises(AppError) as error:
        await rate_limit.enforce(redis, "once:x", 1, 30)

    assert error.value.status == 429
    assert 1 <= int(error.value.headers["Retry-After"]) <= 30


async def test_redis_down_refuses_instead_of_allowing() -> None:
    nowhere = Redis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.2)

    with pytest.raises(RedisConnectionError):
        await rate_limit.enforce(nowhere, "down:x", 5, 60)

    await nowhere.aclose()
