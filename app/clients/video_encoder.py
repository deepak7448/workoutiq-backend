"""The video encoder's own container (ARCHITECTURE §11a step 8; user decision 2026-12-11): ffprobe and ffmpeg
parse untrusted files, so in staging and prod they run in a container with no route to the internet and no
secrets (`app/encoder.py`). The video worker sends it an upload's bytes and takes back the clean MP4."""

import json
from collections.abc import AsyncIterable
from dataclasses import dataclass

import httpx

from app.core.messages import ErrorCode

CLEAN_PATH = "/v1/clean"
# The encoder answers with these headers next to the MP4 bytes.
WIDTH, HEIGHT, DURATION = "X-Video-Width", "X-Video-Height", "X-Video-Duration"


@dataclass(frozen=True)
class CleanVideo:
    data: bytes
    width: int
    height: int
    duration_s: float


class EncoderRefused(Exception):
    """The encoder refused the file; `reason` is an `ErrorCode` value."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# The most of a refusal's JSON body read; the clean MP4 itself is capped at the upload's own limit.
MAX_REFUSAL_BYTES = 4096


async def read_capped(chunks: AsyncIterable[bytes], max_bytes: int) -> bytes | None:
    """A request's or response's body, or None once it passes `max_bytes` (read no further)."""
    data = bytearray()
    async for chunk in chunks:
        data += chunk
        if len(data) > max_bytes:
            return None
    return bytes(data)


def refusal_reason(body: bytes | None) -> str:
    """The encoder's `reason`, if it is one of ours; anything else counts as an unreadable file."""
    try:
        reason = json.loads(body or b"")["reason"]
        return ErrorCode(reason).value
    except (ValueError, KeyError, TypeError):
        return ErrorCode.FILE_UNREADABLE


async def clean_remotely(
    client: httpx.AsyncClient, data: bytes, max_bytes: int, max_seconds: int
) -> CleanVideo:
    """Raises EncoderRefused, or httpx errors when the encoder is down or busy (the job is tried again).
    The answer is read with the same care as an upload: at most `max_bytes`, and headers that must parse
    (services/video.py checks what they say)."""
    params = {"max_bytes": max_bytes, "max_seconds": max_seconds}
    async with client.stream("POST", CLEAN_PATH, content=data, params=params) as response:
        if response.status_code == httpx.codes.UNPROCESSABLE_ENTITY:
            raise EncoderRefused(refusal_reason(await read_capped(response.aiter_bytes(), MAX_REFUSAL_BYTES)))
        response.raise_for_status()
        clean = await read_capped(response.aiter_bytes(), max_bytes)
    if clean is None:
        raise EncoderRefused(ErrorCode.FILE_TOO_LARGE)
    headers = response.headers
    try:
        return CleanVideo(clean, int(headers[WIDTH]), int(headers[HEIGHT]), float(headers[DURATION]))
    except (KeyError, ValueError):
        raise EncoderRefused(ErrorCode.FILE_UNREADABLE) from None
