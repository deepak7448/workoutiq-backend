"""Repeats of the phone's workout writes (ARCHITECTURE §8, layer 2). The database's unique keys already stop
copies; this makes a repeat that arrives while the first is running wait for it, and saves the work of an
unchanged repeat.

- Every write of one workout (C1, C2, C3) runs under that workout's lock.
- C1 and C2 remember only the hash of the body they last applied: no response bodies (health data) in Redis.
  The same body again is answered from the database, as 200.
- A write forgets the workout's remembered hashes, so after an edit, a C2 or a delete, the earlier body sent
  again is applied again rather than skipped.
"""

import hashlib
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Literal

import structlog
from fastapi import Response
from redis.asyncio import Redis
from redis.exceptions import LockError

from app.core.errors import rate_limited

log = structlog.get_logger()

REPLAY_TTL_S = 24 * 3600
# Longer than any sync write takes; it only matters if a process dies holding the lock.
LOCK_TIMEOUT_S = 30
WAIT_S = 5

Part = Literal["workout", "sets"]


def replay_key(user_id: uuid.UUID, client_uuid: uuid.UUID, part: Part) -> str:
    # From the parsed uuid, so upper- and lower-case spellings of one id share a key.
    return f"idem:{user_id}:{client_uuid}:{part}"


@asynccontextmanager
async def workout_lock(redis: Redis, user_id: uuid.UUID, client_uuid: uuid.UUID) -> AsyncIterator[None]:
    """Waits up to WAIT_S for another write of the same workout, then 429 (the phone retries)."""
    lock = redis.lock(
        f"idem-lock:{user_id}:{client_uuid}", timeout=LOCK_TIMEOUT_S, sleep=0.05, blocking_timeout=WAIT_S
    )
    if not await lock.acquire():
        raise rate_limited(1)
    try:
        yield
    finally:
        try:
            await lock.release()
        except LockError:
            log.warning("sync_lock_expired")  # the write outlived LOCK_TIMEOUT_S


async def forget(redis: Redis, user_id: uuid.UUID, client_uuid: uuid.UUID) -> None:
    await redis.delete(*(replay_key(user_id, client_uuid, part) for part in ("workout", "sets")))


async def forget_all(redis: Redis, user_id: uuid.UUID) -> None:
    """Every remembered hash of the person (C4 now; account deletion in phase 10)."""
    keys = [key async for key in redis.scan_iter(match=f"idem:{user_id}:*", count=500)]
    if keys:
        await redis.delete(*keys)


async def apply_once(
    redis: Redis,
    user_id: uuid.UUID,
    client_uuid: uuid.UUID,
    part: Part,
    body: bytes,
    run: Callable[[], Awaitable[Response]],
    replay: Callable[[], Awaitable[Response | None]],
) -> Response:
    """Under `workout_lock`. `replay` reads the answer back from the database (None if it is gone)."""
    key = replay_key(user_id, client_uuid, part)
    body_sha256 = hashlib.sha256(body).hexdigest()
    if await redis.get(key) == body_sha256.encode():
        response = await replay()
        if response is not None:
            return response
    response = await run()  # raises on anything but 2xx
    await forget(redis, user_id, client_uuid)
    await redis.set(key, body_sha256, ex=REPLAY_TTL_S)
    return response
