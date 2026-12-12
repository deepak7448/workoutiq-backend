"""Redis key helpers shared by the API and the services."""

from redis.asyncio import Redis


async def delete_matching(redis: Redis, pattern: str) -> None:
    """Every key matching `pattern`, found with SCAN (KEYS would block Redis while it walks every key)."""
    keys = [key async for key in redis.scan_iter(match=pattern, count=500)]
    if keys:
        await redis.delete(*keys)
