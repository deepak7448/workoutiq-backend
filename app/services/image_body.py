"""Images sent straight to the API (ARCHITECTURE §11a), held in memory until checked. Few are taken at once
and each has a time limit, so many or slow ones can't use up the server's memory."""

import asyncio
import uuid
from collections import Counter
from collections.abc import AsyncIterable, Iterator
from contextlib import contextmanager

from app.core.errors import AppError
from app.core.messages import ErrorCode
from app.core.streams import read_capped
from app.services.file_checks import FileRefused

IMAGE_READ_TIMEOUT_S = 60
BUSY_RETRY_AFTER_S = 5
# 8 images of 5 MB are 40 MB: the smallest server has 500 MB.
IMAGES_AT_ONCE = 8
IMAGES_PER_PERSON = 2

# How many this process works on, by person.
running: Counter[uuid.UUID] = Counter()


@contextmanager
def image_slot(user_id: uuid.UUID) -> Iterator[None]:
    """Held while an image is read, checked and stored; with none free, a 503 to send again soon."""
    if running.total() >= IMAGES_AT_ONCE or running[user_id] >= IMAGES_PER_PERSON:
        raise AppError(ErrorCode.UNAVAILABLE, headers={"Retry-After": str(BUSY_RETRY_AFTER_S)})
    running[user_id] += 1
    try:
        yield
    finally:
        running[user_id] -= 1
        if not running[user_id]:
            del running[user_id]


async def read_image(body: AsyncIterable[bytes], max_bytes: int) -> bytes:
    """Raises FileRefused when it is too large."""
    try:
        async with asyncio.timeout(IMAGE_READ_TIMEOUT_S):
            data = await read_capped(body, max_bytes)
    except TimeoutError:
        raise AppError(ErrorCode.UPLOAD_FAILED) from None
    if data is None:
        raise FileRefused(ErrorCode.FILE_TOO_LARGE)
    return data
