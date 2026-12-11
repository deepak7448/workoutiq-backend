"""Rate limits (ARCHITECTURE §9) with the `limits` package: a moving window in Redis.

`limits` checks and records a hit in one Lua script, so parallel requests can't pass the limit, and a refused
hit isn't recorded, so waiting out Retry-After always works. Redis errors are raised, never swallowed: a
limit that can't be checked refuses (503 through the error handlers).
"""

import math
import time
import uuid
from weakref import WeakKeyDictionary

from limits import RateLimitItemPerSecond
from limits.aio.storage import RedisStorage
from limits.aio.strategies import MovingWindowRateLimiter
from redis.asyncio import Redis

from app.core.errors import rate_limited

# One limiter per Redis client, sharing that client's connection pool (built on first use, not per request).
LIMITERS: WeakKeyDictionary[Redis, MovingWindowRateLimiter] = WeakKeyDictionary()


class Limit(RateLimitItemPerSecond):
    """`limit` hits per `window_s` seconds, stored under our own key (`rlw:login:{ip}:{email}`) rather than
    limits' `LIMITER/{key}/{amount}/{window}/second`, so each key keeps one meaning. The `rlw` prefix (moving
    window, a Redis list) differs from the old limiter's `rl` (a sorted set), so old keys are ignored."""

    def key_for(self, *identifiers: bytes | str | int | float) -> str:
        return str(identifiers[0])


def limiter(redis: Redis) -> MovingWindowRateLimiter:
    if redis not in LIMITERS:
        # limits documents `connection_pool`, but types its options as plain values.
        pool = redis.connection_pool
        storage = RedisStorage(
            "async+redis://",
            implementation="redispy",
            key_prefix="rlw",
            connection_pool=pool,  # type: ignore[arg-type]
        )
        LIMITERS[redis] = MovingWindowRateLimiter(storage)
    return LIMITERS[redis]


async def retry_after(redis: Redis, key: str, limit: int, window_s: int, cost: int = 1) -> int:
    """Records `cost` hits, all or none. Returns 0 if allowed, else the seconds to wait (at least 1)."""
    item, rate_limiter = Limit(limit, window_s), limiter(redis)
    if await rate_limiter.hit(item, key, cost=cost):
        return 0
    return await seconds_to_wait(rate_limiter, item, key)


async def wait_needed(redis: Redis, key: str, limit: int, window_s: int) -> int:
    """Like retry_after, but records nothing: for limits that only count failures."""
    item, rate_limiter = Limit(limit, window_s), limiter(redis)
    if await rate_limiter.test(item, key):
        return 0
    return await seconds_to_wait(rate_limiter, item, key)


async def seconds_to_wait(rate_limiter: MovingWindowRateLimiter, item: Limit, key: str) -> int:
    stats = await rate_limiter.get_window_stats(item, key)
    return max(1, math.ceil(stats.reset_time - time.time()))


async def enforce(redis: Redis, key: str, limit: int, window_s: int, cost: int = 1) -> None:
    """Raises 429 `rate_limited` with Retry-After when the window is full."""
    wait_s = await retry_after(redis, key, limit, window_s, cost)
    if wait_s:
        raise rate_limited(wait_s)


DAY_S = 24 * 3600


async def count_health_upload(redis: Redis, user_id: uuid.UUID, limit: int) -> None:
    """DECISIONS 2026-12-10: a cap on health uploads (C6, C9, activity) per person in any 24 h
    (`limits.daily.health_uploads`). The services count an upload only once it is valid and allowed, so
    refused ones (422) never use the day up."""
    await enforce(redis, f"health_day:{user_id}", limit, DAY_S)


async def count_new_sessions(redis: Redis, user_id: uuid.UUID, new: int, limit: int) -> None:
    """User decision 2026-12-10: a cap on NEW activity sessions per person in any 24 h (updates are free), so
    a first multi-year import spreads over a few days (`limits.daily.new_activity_sessions`). Raises 429
    before the sync commits when these `new` sessions would pass it."""
    if new:
        await enforce(redis, f"activity_sessions_day:{user_id}", limit, DAY_S, cost=new)


async def failures_reached(redis: Redis, key: str, limit: int, window_s: int) -> bool:
    """Records one failure; True once `limit` failures fall in the window (this one included). The window
    refuses a hit once it holds `limit - 1`, and that refusal is the limit-th failure."""
    return await retry_after(redis, key, limit - 1, window_s) > 0
