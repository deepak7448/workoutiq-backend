"""The video encoder's own container (app/encoder.py) and the worker's client for it: the same clean copy and
the same refusals as encoding in the worker, over HTTP (here in memory)."""

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from app.clients.video_encoder import CLEAN_PATH, DURATION, HEIGHT, WIDTH, EncoderRefused, clean_remotely
from app.core.messages import ErrorCode
from app.encoder import app, one_at_a_time
from app.services.file_checks import FileRefused
from app.services.video import checked_video
from tests.fakes import MemoryStorage
from tests.unit.test_video import FFMPEG, MAX_BYTES, clip

pytestmark = [pytest.mark.unit, pytest.mark.skipif(FFMPEG is None, reason="ffmpeg is not installed")]


@pytest.fixture
async def encoder() -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://encoder") as client:
        yield client


async def test_the_worker_gets_the_clean_copy_back(encoder: AsyncClient, tmp_path: Path) -> None:
    storage = MemoryStorage()
    await storage.write("staging/v1", clip(tmp_path, "in.mp4"), "video/mp4")

    kept = await checked_video(storage, "staging/v1", MAX_BYTES, 60, encoder)

    assert kept.data[4:8] == b"ftyp"
    assert b"Secret" not in kept.data
    assert (kept.width, kept.height) == (160, 120)
    assert 0.9 <= kept.duration_s <= 1.1


async def test_a_refusal_comes_back_as_the_same_reason(encoder: AsyncClient, tmp_path: Path) -> None:
    storage = MemoryStorage()
    await storage.write("staging/v2", clip(tmp_path, "in.mp4") + b"<script>", "video/mp4")

    with pytest.raises(FileRefused) as caught:
        await checked_video(storage, "staging/v2", MAX_BYTES, 60, encoder)

    assert caught.value.reason == ErrorCode.FILE_HAS_HIDDEN_CONTENT


async def test_the_encoder_stops_reading_past_the_limit(encoder: AsyncClient) -> None:
    response = await encoder.post(
        CLEAN_PATH, content=b"\0" * 2048, params={"max_bytes": 1024, "max_seconds": 60}
    )

    assert (response.status_code, response.json()) == (422, {"reason": "file_too_large"})


async def test_the_encoder_keeps_its_own_ceilings(encoder: AsyncClient, tmp_path: Path) -> None:
    """A worker asking for more than 60 s still gets the 60 s ceiling (DECISIONS D-14)."""
    long_clip = clip(tmp_path, "long.mp4", 61)

    with pytest.raises(EncoderRefused) as caught:
        await clean_remotely(encoder, long_clip, MAX_BYTES, 3600)

    assert caught.value.reason == ErrorCode.VIDEO_TOO_LONG


async def test_a_bad_request_is_400(encoder: AsyncClient) -> None:
    response = await encoder.post(CLEAN_PATH, content=b"x", params={"max_bytes": "lots"})

    assert response.status_code == 400


async def test_a_second_request_is_turned_away_while_one_runs(encoder: AsyncClient) -> None:
    """No queue of buffered bodies: the worker gets a 503 and tries again later."""
    async with one_at_a_time, asyncio.timeout(5):  # waiting for the lock would hang: fail instead
        response = await encoder.post(CLEAN_PATH, content=b"x", params={"max_bytes": 10, "max_seconds": 60})

    assert response.status_code == 503


def answering(content: bytes, headers: dict[str, str], status: int = 200) -> AsyncClient:
    """A worker-side client whose "encoder" gives this answer (a compromised one could give anything)."""
    reply = httpx.Response(status, content=content, headers=headers)
    return AsyncClient(transport=httpx.MockTransport(lambda _request: reply), base_url="http://encoder")


SIZES = {WIDTH: "160", HEIGHT: "120", DURATION: "1.0"}


async def test_an_answer_over_the_limit_is_refused_unread() -> None:
    async with answering(b"\0" * 2048, SIZES) as client:
        with pytest.raises(EncoderRefused) as caught:
            await clean_remotely(client, b"in", 1024, 60)

    assert caught.value.reason == ErrorCode.FILE_TOO_LARGE


@pytest.mark.parametrize(
    "headers",
    [{}, {**SIZES, WIDTH: "wide"}],
)
async def test_an_answer_without_readable_sizes_is_refused(headers: dict[str, str]) -> None:
    async with answering(b"data", headers) as client:
        with pytest.raises(EncoderRefused) as caught:
            await clean_remotely(client, b"in", 1024, 60)

    assert caught.value.reason == ErrorCode.FILE_UNREADABLE


async def test_an_unknown_refusal_reason_counts_as_unreadable() -> None:
    async with answering(b'{"reason": "<script>"}', {}, status=422) as client:
        with pytest.raises(EncoderRefused) as caught:
            await clean_remotely(client, b"in", 1024, 60)

    assert caught.value.reason == ErrorCode.FILE_UNREADABLE


@pytest.mark.parametrize(
    ("body", "headers"),
    [
        (b"<html>not a video</html>", SIZES),  # not an MP4 by its bytes
        (None, {**SIZES, WIDTH: "100000"}),  # bigger than 4K
        (None, {**SIZES, HEIGHT: "0"}),
        (None, {**SIZES, DURATION: "61"}),  # longer than asked
        (None, {**SIZES, DURATION: "nan"}),
    ],
)
async def test_the_worker_checks_what_the_encoder_says(
    tmp_path: Path, body: bytes | None, headers: dict[str, str]
) -> None:
    storage = MemoryStorage()
    await storage.write("staging/v3", clip(tmp_path, "in.mp4"), "video/mp4")

    async with answering(body or clip(tmp_path, "out.mp4"), headers) as client:
        with pytest.raises(FileRefused) as caught:
            await checked_video(storage, "staging/v3", MAX_BYTES, 60, client)

    assert caught.value.reason == ErrorCode.FILE_UNREADABLE


async def test_the_worker_refuses_an_answer_with_data_after_its_last_box(tmp_path: Path) -> None:
    storage = MemoryStorage()
    await storage.write("staging/v4", clip(tmp_path, "in.mp4"), "video/mp4")
    appended = clip(tmp_path, "out.mp4") + b"<?php system($_GET['c']); ?>"

    async with answering(appended, SIZES) as client:
        with pytest.raises(FileRefused) as caught:
            await checked_video(storage, "staging/v4", MAX_BYTES, 60, client)

    assert caught.value.reason == ErrorCode.FILE_HAS_HIDDEN_CONTENT
