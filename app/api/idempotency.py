"""Repeats of the phone's writes (ARCHITECTURE §8). Workout writes (layer 2): the database's unique keys
already stop copies; this makes a repeat that arrives while the first is running wait for it, and saves
the work of an unchanged repeat.

- Every write of one workout (C1, C2, C3) runs under that workout's lock.
- C1 and C2 remember only the hash of the body they last applied: no response bodies (health data) in Redis.
  The same body again is answered from the database, as 200.
- A write forgets the workout's remembered hashes, so after an edit, a C2 or a delete, the earlier body sent
  again is applied again rather than skipped.

IK POSTs (layer 3, food log and measurements): each key keeps `{body_sha256, status}`. The same key with
another body is refused; with the same body it is a replay, answered from the database with the stored status
and nothing written (a later edit under another key stays). The coach chat streams its answer, so its key is
claimed before the answer starts and keeps `{body_sha256, answer_id}`: a repeat replays that saved answer.
The claim is short (CLAIM_TTL_S); when the stream ends it is made REPLAY_TTL_S long if the answer was saved,
and released if not (nothing to replay).
"""

import hashlib
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Literal

import structlog
from fastapi import Response
from redis.asyncio import Redis
from redis.exceptions import LockError

from app.core.errors import AppError, rate_limited
from app.core.messages import ErrorCode

log = structlog.get_logger()

REPLAY_TTL_S = 24 * 3600
# A coach chat's key while its answer runs. An answer takes seconds (max_tokens is small), so this only
# matters when the server dies mid-answer: the key then frees itself after this long instead of a day.
CLAIM_TTL_S = 5 * 60
# Longer than any sync write takes; it only matters if a process dies holding the lock.
LOCK_TIMEOUT_S = 30
WAIT_S = 5

Part = Literal["workout", "sets"]
# The Idempotency-Key the phone sends: printable ASCII, a UUID in practice.
IDEMPOTENCY_KEY_PATTERN = r"^[!-~]{1,128}$"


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


def ik_key(user_id: uuid.UUID, scope: str, key: str) -> str:
    return f"ik:{user_id}:{scope}:{key}"


async def stored_status(redis: Redis, user_id: uuid.UUID, scope: str, key: str, body: str) -> int | None:
    """IK POSTs (§8 layer 3): the status first answered for this key and body (a replay), or None for a new
    key. A key that came with a different body in the last 24 h → 422 `idempotency_key_reused`."""
    seen = await redis.get(ik_key(user_id, scope, key))
    if seen is None:
        return None
    stored = json.loads(seen)
    if stored["body_sha256"] != body_hash(body):
        raise AppError(ErrorCode.IDEMPOTENCY_KEY_REUSED)
    status: int = stored["status"]
    return status


async def remember_key(
    redis: Redis, user_id: uuid.UUID, scope: str, key: str, body: str, status: int
) -> None:
    """After the write succeeded, so a refused body (422) can be fixed and sent again under the same key."""
    stored = {"body_sha256": body_hash(body), "status": status}
    await redis.set(ik_key(user_id, scope, key), json.dumps(stored), ex=REPLAY_TTL_S)


def body_hash(body: str) -> str:
    return hashlib.sha256(body.encode()).hexdigest()


async def claim_key(
    redis: Redis, user_id: uuid.UUID, scope: str, key: str, body: str, answer_id: str
) -> str | None:
    """Streamed IK POSTs (the coach chat): None when this request is the first with the key (it now holds
    `answer_id`), else the first request's answer id to replay. The same key with another body → 422."""
    claim = json.dumps({"body_sha256": body_hash(body), "answer_id": answer_id})
    if await redis.set(ik_key(user_id, scope, key), claim, nx=True, ex=CLAIM_TTL_S):
        return None
    seen = await redis.get(ik_key(user_id, scope, key))
    if seen is None:  # expired a moment ago
        return await claim_key(redis, user_id, scope, key, body, answer_id)
    first = json.loads(seen)
    if first["body_sha256"] != body_hash(body):
        raise AppError(ErrorCode.IDEMPOTENCY_KEY_REUSED)
    first_answer: str = first["answer_id"]
    return first_answer


async def keep_key(redis: Redis, user_id: uuid.UUID, scope: str, key: str) -> None:
    """The answer has ended (and is saved): its replay is kept for the usual REPLAY_TTL_S."""
    await redis.expire(ik_key(user_id, scope, key), REPLAY_TTL_S)


async def release_key(redis: Redis, user_id: uuid.UUID, scope: str, key: str) -> None:
    """The request was refused (403, 429, 503…): the same key may try again."""
    await redis.delete(ik_key(user_id, scope, key))
