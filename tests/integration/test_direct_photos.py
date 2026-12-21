"""Photos sent straight to the API (ARCHITECTURE §11a): checked before the answer, only the clean copy stored,
nothing in `staging/`."""

import asyncio
import io
import uuid
from collections.abc import AsyncIterator
from datetime import date
from typing import Any

import pytest
from httpx import Response
from PIL import Image

from app.models.body import ProgressPhoto
from app.models.configuration import ConfigKey
from app.services import image_body, uploads
from app.services.file_checks import checked_image
from tests.conftest import Api
from tests.helpers import error_code, save_config, signed_in
from tests.integration.test_photo_identity import count_uploads, photos, start
from tests.integration.test_uploads import PHOTOS, image_bytes, jpeg_with_gps, run_check, stored

pytestmark = pytest.mark.integration

AVATAR = "/api/v1/me/avatar"
CHECKED_IMAGE = "app.services.uploads.checked_image"


async def put(
    api: Api, headers: dict[str, str], photo: str, data: Any = None, day: str = "2026-12-03"
) -> Response:
    content = image_bytes() if data is None else data
    return await api.client.put(
        f"{PHOTOS}/{photo}",
        params={"taken_on": day},
        content=content,
        headers=headers | {"Content-Type": "image/webp"},
    )


def new_id() -> str:
    return str(uuid.uuid4())


class Check:
    """Stops the next file check until `go` is set."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.begun, self.go = asyncio.Event(), asyncio.Event()

        async def waiting(*args: Any, **kwargs: Any) -> Any:
            monkeypatch.setattr(CHECKED_IMAGE, checked_image)
            self.begun.set()
            await self.go.wait()
            return await checked_image(*args, **kwargs)

        monkeypatch.setattr(CHECKED_IMAGE, waiting)


async def test_a_photo_is_kept_clean_and_never_staged(api: Api) -> None:
    headers, photo = await signed_in(api), new_id()

    answer = await put(api, headers, photo, jpeg_with_gps())

    assert answer.status_code == 200, answer.text
    kept = await photos(api, headers)
    assert [(p["client_uuid"], p["taken_on"]) for p in kept] == [(photo, "2026-12-03")]
    assert (answer.json()["status"], answer.json()["result"]) == ("ready", {"photo_id": kept[0]["id"]})
    assert len(api.storage.objects) == len(stored(api)) == 2  # the photo and its thumbnail, nothing else
    for data in stored(api):
        assert not Image.open(io.BytesIO(data)).getexif()
        assert b"PhoneCam" not in data
    assert await count_uploads(api) == 0


async def test_sent_again_it_is_one_photo_counted_once(api: Api) -> None:
    headers, photo = await signed_in(api), new_id()

    first, again = await put(api, headers, photo), await put(api, headers, photo)

    assert first.json() == again.json()
    assert len(await photos(api, headers)) == 1
    redis = api.app.state.redis
    counted = [await redis.llen(key) for key in await redis.keys("*photo_day:*")]
    assert counted == [1]


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (b"", "file_type_not_allowed"),
        (b"<svg onload=alert(1)>" * 40, "file_type_not_allowed"),
        (image_bytes() + b"<?php echo 1; ?>", "file_has_hidden_content"),
        (image_bytes(size=(400, 400))[:900], "file_unreadable"),
        (image_bytes("WEBP", (4001, 3000)), "file_too_large"),
    ],
    ids=["empty", "svg", "script", "cut_short", "too_many_pixels"],
)
async def test_a_bad_file_is_refused_in_the_answer(api: Api, data: bytes, reason: str) -> None:
    headers = await signed_in(api)

    for refused in (
        await put(api, headers, new_id(), data),
        await api.client.put(AVATAR, content=data, headers=headers),
    ):
        assert (refused.status_code, error_code(refused)) == (422, reason)
    assert api.storage.objects == {}
    assert await count_uploads(api) == 0


async def chunks(total: int) -> AsyncIterator[bytes]:
    for _ in range(total // 2**16):
        yield b"x" * 2**16


async def test_a_file_over_the_limit_is_refused(api: Api) -> None:
    headers, size = await signed_in(api), 5 * 2**20

    declared = await put(api, headers, new_id(), b"x" * (size + 1))
    undeclared = await put(api, headers, new_id(), chunks(size + 2**17))
    await save_config(api, ConfigKey.UPLOADS, {"photo_max_mb": 1, "max_photos_total": 1000})
    over_the_setting = await put(api, headers, new_id(), b"x" * (2**20 + 1))

    assert (declared.status_code, error_code(declared)) == (413, "payload_too_large")
    assert undeclared.status_code in (413, 422)
    assert (over_the_setting.status_code, error_code(over_the_setting)) == (422, "file_too_large")
    assert api.storage.objects == {}


async def test_an_old_saved_10_mb_limit_counts_as_5(api: Api) -> None:
    """The live database may still hold the old default."""
    await save_config(api, ConfigKey.UPLOADS, {"photo_max_mb": 10, "max_photos_total": 1000})

    config = (await api.client.get("/api/v1/meta/app-config")).json()

    assert config["uploads"]["photo_max_mb"] == 5


async def test_only_these_routes_take_a_large_body(api: Api) -> None:
    headers = await signed_in(api)
    large = b"x" * 1_000_001

    for method, path in (
        ("PUT", "/api/v1/me/goals"),
        ("POST", f"{PHOTOS}/uploads"),
        ("POST", AVATAR),
        ("PUT", f"{PHOTOS}/{new_id()}/more"),
    ):
        answer = await api.client.request(method, path, content=large, headers=headers)
        assert (answer.status_code, error_code(answer)) == (413, "payload_too_large"), path


async def test_a_wrong_day_is_a_field_problem_and_signing_in_is_needed(api: Api) -> None:
    headers = await signed_in(api)

    wrong_day = await put(api, headers, new_id(), day="2999-01-01")

    assert wrong_day.status_code == 422
    assert set(wrong_day.json()["error"]["fields"]) == {"taken_on"}
    assert (await put(api, {}, new_id())).status_code == 401
    assert (await api.client.put(AVATAR, content=image_bytes())).status_code == 401


async def test_one_persons_photo_never_touches_anothers(api: Api) -> None:
    first, other = await signed_in(api), await signed_in(api, "other@example.com")
    photo = new_id()

    await put(api, first, photo)
    await put(api, other, photo)
    await api.client.delete(f"{PHOTOS}/{photo}", headers=other)

    assert len(await photos(api, first)) == 1
    assert await photos(api, other) == []
    assert len(stored(api)) == 2


async def test_the_daily_and_total_limits_hold(api: Api) -> None:
    headers = await signed_in(api)
    limit = 100
    await save_config(api, ConfigKey.UPLOADS, {"photo_max_mb": 5, "max_photos_total": limit})
    async with api.db() as db:
        user_id = (await api.client.get("/api/v1/me", headers=headers)).json()["id"]
        db.add_all(
            ProgressPhoto(
                user_id=uuid.UUID(user_id), client_uuid=uuid.uuid4(), taken_on=date(2026, 12, 1),
                object_key="k", thumb_object_key="t", width_px=1, height_px=1, size_bytes=1,
            )
            for _ in range(limit)
        )  # fmt: skip
        await db.commit()
    full = await put(api, headers, new_id())

    other = await signed_in(api, "other@example.com")
    sent = [(await put(api, other, new_id())).status_code for _ in range(21)]

    assert (full.status_code, error_code(full)) == (422, "photo_limit_reached")
    assert sent == [200] * 20 + [429]


async def test_storage_down_keeps_nothing_and_sending_again_works(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers, photo = await signed_in(api), new_id()
    real = api.storage.write

    async def fails_at_the_thumbnail(key: str, data: bytes, content_type: str) -> None:
        if key.endswith("_thumb.webp"):
            raise RuntimeError("storage is down")
        await real(key, data, content_type)

    with monkeypatch.context() as patched:
        patched.setattr(api.storage, "write", fails_at_the_thumbnail)
        failed = await put(api, headers, photo)
    left = dict(api.storage.objects)
    again = await put(api, headers, photo)

    assert (failed.status_code, error_code(failed)) == (503, "upload_failed")
    assert left == {}
    assert again.status_code == 200
    counted = [await api.app.state.redis.llen(k) for k in await api.app.state.redis.keys("*photo_day:*")]
    assert counted == [1]  # the day isn't used up by tries


async def test_a_photo_deleted_during_its_check_stays_deleted(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers, photo = await signed_in(api), new_id()
    check = Check(monkeypatch)
    sending = asyncio.create_task(put(api, headers, photo))
    await check.begun.wait()

    deleted = await api.client.delete(f"{PHOTOS}/{photo}", headers=headers)
    check.go.set()

    assert deleted.status_code == 204
    assert (await sending).status_code == 503
    assert await photos(api, headers) == []
    assert api.storage.objects == {}


async def test_a_second_try_takes_over_from_one_whose_answer_was_lost(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers, photo = await signed_in(api), new_id()
    check = Check(monkeypatch)
    lost = asyncio.create_task(put(api, headers, photo))
    await check.begun.wait()

    again = await put(api, headers, photo)
    check.go.set()
    await lost

    assert again.status_code == 200
    assert len(await photos(api, headers)) == 1
    assert len(stored(api)) == 2


async def test_no_database_connection_is_held_during_the_check(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = await signed_in(api)
    check = Check(monkeypatch)
    sending = asyncio.create_task(put(api, headers, new_id()))
    await check.begun.wait()

    in_use = api.app.state.engine.pool.checkedout()
    check.go.set()

    assert (await sending).status_code == 200
    assert in_use == 0


async def test_a_staged_upload_of_the_old_app_is_taken_over(api: Api) -> None:
    """An update of the app with a half-finished upload: started, sent to storage, not checked yet."""
    headers, photo = await signed_in(api), new_id()
    old = (await start(api, headers, photo)).json()
    await api.storage.write(f"staging/{old['id']}", image_bytes(), "image/jpeg")
    await api.client.post(f"/api/v1/uploads/{old['id']}/complete", headers=headers)

    sent = await put(api, headers, photo)
    await run_check(api, old["id"])  # the old check still runs: it finds nothing to do

    assert sent.status_code == 200
    assert len(await photos(api, headers)) == 1
    assert not any(key.startswith("staging/") for key in api.storage.objects)


async def test_the_avatar_sent_last_wins(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    headers = await signed_in(api)
    check = Check(monkeypatch)
    first = asyncio.create_task(api.client.put(AVATAR, content=image_bytes(), headers=headers))
    await check.begun.wait()

    second = await api.client.put(AVATAR, content=image_bytes(size=(900, 900)), headers=headers)
    check.go.set()

    assert (second.status_code, second.json()["status"]) == (200, "ready")
    assert (await first).status_code == 503
    (kept,) = stored(api)
    assert Image.open(io.BytesIO(kept)).size == (512, 512)


async def test_a_new_avatar_replaces_the_old_file_and_a_delete_wins(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = await signed_in(api)
    for _ in range(2):
        assert (await api.client.put(AVATAR, content=image_bytes(), headers=headers)).status_code == 200
    assert len(api.storage.objects) == 1
    check = Check(monkeypatch)
    sending = asyncio.create_task(api.client.put(AVATAR, content=image_bytes(), headers=headers))
    await check.begun.wait()

    await api.client.delete(AVATAR, headers=headers)
    check.go.set()

    assert (await sending).status_code == 503
    assert api.storage.objects == {}
    assert (await api.client.get("/api/v1/me", headers=headers)).json()["profile"]["avatar_url"] is None


async def test_one_person_cant_take_every_place(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    headers = await signed_in(api)
    monkeypatch.setattr(image_body, "IMAGES_PER_PERSON", 1)
    check = Check(monkeypatch)
    sending = asyncio.create_task(put(api, headers, new_id()))
    await check.begun.wait()

    busy = await put(api, headers, new_id())
    check.go.set()

    assert (busy.status_code, busy.headers["Retry-After"]) == (503, "5")
    assert (await sending).status_code == 200
    assert (await put(api, headers, new_id())).status_code == 200  # the place is free again
    assert not image_body.running


async def test_a_phone_that_stops_sending_gives_its_place_back(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = await signed_in(api)
    monkeypatch.setattr(image_body, "IMAGE_READ_TIMEOUT_S", 0.1)

    async def stalls() -> AsyncIterator[bytes]:
        yield b"x"
        await asyncio.sleep(10)

    answer = await put(api, headers, new_id(), stalls())

    assert (answer.status_code, error_code(answer)) == (503, "upload_failed")
    assert not image_body.running
    assert await photos(api, headers) == []


async def test_a_photo_deleted_while_its_file_comes_in_stays_deleted(api: Api) -> None:
    headers, photo = await signed_in(api), new_id()
    begun, go = asyncio.Event(), asyncio.Event()

    async def slow() -> AsyncIterator[bytes]:
        data = image_bytes()
        yield data[:100]
        begun.set()
        await go.wait()
        yield data[100:]

    sending = asyncio.create_task(put(api, headers, photo, slow()))
    await begun.wait()

    await api.client.delete(f"{PHOTOS}/{photo}", headers=headers)
    go.set()

    assert error_code(await sending) == "upload_failed"
    assert await photos(api, headers) == []
    assert api.storage.objects == {}


async def test_a_failed_save_never_deletes_the_files_of_a_newer_try(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first try loses its row lock (its connection broke) while it writes; a newer try saves it."""
    headers, photo = await signed_in(api), new_id()
    real, newer = uploads.keep_image, []

    async def breaks(session: Any, *args: Any) -> Any:
        monkeypatch.setattr(uploads, "keep_image", real)
        await session.rollback()
        newer.append(await put(api, headers, photo))
        raise RuntimeError("connection lost")

    monkeypatch.setattr(uploads, "keep_image", breaks)

    failed = await put(api, headers, photo)

    assert (failed.status_code, newer[0].status_code) == (503, 200)
    assert len(await photos(api, headers)) == 1
    assert len(stored(api)) == 2
