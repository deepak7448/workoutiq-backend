"""Redis sliding-window limits (ARCHITECTURE §9). A small Lua script, no extra library."""

import time
import uuid
from collections.abc import Awaitable
from typing import cast

from redis.asyncio import Redis

from app.core.errors import rate_limited

# Atomic: drop hits older than the window; if the window is full, return the seconds until the oldest hit
# leaves it; else record this hit and return 0. Refused hits aren't recorded, so waiting Retry-After works.
SLIDING_WINDOW = """
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - window)
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[3]) then
  local oldest = tonumber(redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')[2])
  return math.max(1, math.ceil(oldest + window - now))
end
redis.call('ZADD', KEYS[1], now, ARGV[4])
redis.call('EXPIRE', KEYS[1], window)
return 0
"""


async def retry_after(redis: Redis, key: str, limit: int, window_s: int) -> int:
    """Records one hit. Returns 0 if it was allowed, else the seconds to wait."""
    args = (str(time.time()), str(window_s), str(limit), uuid.uuid4().hex)
    # redis-py types eval() for both its sync and async clients; on the async one it is awaitable.
    result = await cast(Awaitable[int], redis.eval(SLIDING_WINDOW, 1, f"rl:{key}", *args))
    return int(result)


async def enforce(redis: Redis, key: str, limit: int, window_s: int) -> None:
    """Raises 429 `rate_limited` with Retry-After when the window is full."""
    wait_s = await retry_after(redis, key, limit, window_s)
    if wait_s:
        raise rate_limited(wait_s)


async def failures_reached(redis: Redis, key: str, limit: int, window_s: int) -> bool:
    """Records one failure; True once `limit` failures fall in the window (this one included). The window
    refuses a hit once it holds `limit - 1`, and that refusal is the limit-th failure."""
    return await retry_after(redis, key, limit - 1, window_s) > 0
