"""A progress photo is the phone's `client_uuid` (ARCHITECTURE §7, API.md §11): starting again never makes a
copy or counts twice, and a photo deleted by that id never appears later, whatever its upload was doing. The
profile photo has one slot and no id; its delete stops a running upload the same way."""

import asyncio
import uuid
from typing import Any

import pytest
from arq import Retry
from httpx import Response
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError

from app.models.body import ProgressPhoto
from app.models.catalogue import MediaUpload
from app.models.configuration import ConfigKey
from tests.conftest import Api
from tests.fakes import MemoryStorage
from tests.helpers import save_config, signed_in, wait_until_blocked_on
from tests.integration.test_uploads import (
    AVATAR_UPLOADS,
    PHOTOS,
    image_bytes,
    run_check,
    start_avatar,
    stored,
)

pytestmark = pytest.mark.integration

DATA = image_bytes()


async def start(api: Api, headers: dict[str, str], client_uuid: str, **changes: Any) -> Response:
    body = {
        "client_uuid": client_uuid,
        "taken_on": "2026-12-03",
        "content_type": "image/jpeg",
        "size": len(DATA),
    }
    return await api.client.post(f"{PHOTOS}/uploads", json=body | changes, headers=headers)


async def put_and_complete(api: Api, headers: dict[str, str], upload_id: str) -> Response:
    await api.storage.write(f"staging/{upload_id}", DATA, "image/jpeg")
    return await api.client.post(f"/api/v1/uploads/{upload_id}/complete", headers=headers)


async def pending_photo(api: Api, headers: dict[str, str], client_uuid: str) -> str:
    """A photo whose file is up and whose check is queued. Returns the upload's id."""
    upload_id: str = (await start(api, headers, client_uuid)).json()["id"]
    assert (await put_and_complete(api, headers, upload_id)).json()["status"] == "pending"
    return upload_id


async def kept_photo(api: Api, headers: dict[str, str], client_uuid: str) -> str:
    upload_id = await pending_photo(api, headers, client_uuid)
    await run_check(api, upload_id)
    return upload_id


async def forget_uploads(api: Api) -> None:
    """What the nightly purge does about a day later."""
    async with api.db() as session:
        await session.execute(delete(MediaUpload))
        await session.commit()


async def photos(api: Api, headers: dict[str, str]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = (await api.client.get(PHOTOS, headers=headers)).json()["items"]
    return items


async def count_uploads(api: Api) -> int:
    async with api.db() as session:
        return await session.scalar(select(func.count()).select_from(MediaUpload)) or 0


# --- starting again ---


async def test_a_start_whose_answer_was_lost_gives_the_same_upload(api: Api) -> None:
    headers = await signed_in(api)
    photo = str(uuid.uuid4())

    first = await start(api, headers, photo)
    again = await start(api, headers, photo, content_type="image/webp", size=99, taken_on="2026-12-04")

    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json()["id"] == first.json()["id"]
    assert again.json()["status"] == "awaiting_upload"
    # The fresh link is for the file as described now.
    assert again.json()["upload_headers"] == {"Content-Type": "image/webp", "Content-Length": "99"}
    assert await count_uploads(api) == 1
    await put_and_complete(api, headers, first.json()["id"])
    await run_check(api, first.json()["id"])
    [kept] = await photos(api, headers)
    assert (kept["client_uuid"], kept["taken_on"]) == (photo, "2026-12-04")


async def test_starting_again_counts_once_against_the_limits(api: Api) -> None:
    """25 starts of one photo, past the 20 an hour; then 19 more photos fit and the next doesn't."""
    headers = await signed_in(api)
    photo = str(uuid.uuid4())

    repeats = [(await start(api, headers, photo)).status_code for _ in range(25)]
    others = [(await start(api, headers, str(uuid.uuid4()))).status_code for _ in range(20)]

    assert repeats == [201] + [200] * 24
    assert others == [201] * 19 + [429]
    assert (await start(api, headers, photo)).status_code == 200  # still, with the limit reached


async def test_starting_while_the_check_runs_shows_it_running(api: Api) -> None:
    headers = await signed_in(api)
    photo = str(uuid.uuid4())
    upload_id = await pending_photo(api, headers, photo)

    again = await start(api, headers, photo)

    assert again.status_code == 200
    assert (again.json()["id"], again.json()["status"]) == (upload_id, "pending")
    assert again.json()["upload_url"] is None


@pytest.mark.parametrize("forgotten", [False, True])
async def test_starting_a_photo_that_is_kept_says_so(api: Api, forgotten: bool) -> None:
    headers = await signed_in(api)
    photo = str(uuid.uuid4())
    upload_id = await kept_photo(api, headers, photo)
    if forgotten:
        await forget_uploads(api)
    # Neither the size allowed now nor a full account matters to a photo that is already there.
    await save_config(api, ConfigKey.UPLOADS, {"photo_max_mb": 1, "max_photos_total": 100})

    again = await start(api, headers, photo, size=2 * 1024 * 1024)

    assert again.status_code == 200
    assert again.json() == {
        "id": upload_id,
        "status": "ready",
        "upload_url": None,
        "upload_headers": None,
        "expires_at": None,
        "reason": None,
        "result": {"photo_id": upload_id},
    }
    assert len(await photos(api, headers)) == 1


@pytest.mark.parametrize("ended", ["rejected", "expired"])
async def test_starting_after_a_failed_upload_begins_a_new_one(api: Api, ended: str) -> None:
    headers = await signed_in(api)
    photo = str(uuid.uuid4())
    failed = (await start(api, headers, photo)).json()["id"]
    async with api.db() as session:
        await session.execute(update(MediaUpload).values(status=ended))
        await session.commit()

    again = await start(api, headers, photo)

    assert (again.status_code, again.json()["status"]) == (201, "awaiting_upload")
    assert again.json()["id"] != failed
    assert await count_uploads(api) == 1


async def test_two_starts_at_once_make_one_upload(api: Api) -> None:
    headers = await signed_in(api)
    photo = str(uuid.uuid4())

    answers = await asyncio.gather(*(start(api, headers, photo) for _ in range(6)))

    assert sorted(answer.status_code for answer in answers) == [200] * 5 + [201]
    assert len({answer.json()["id"] for answer in answers}) == 1


async def test_the_same_id_of_two_people_is_two_photos(api: Api) -> None:
    asha, ravi = await signed_in(api), await signed_in(api, "ravi@example.com")
    photo = str(uuid.uuid4())
    await kept_photo(api, asha, photo)

    assert (await start(api, ravi, photo)).status_code == 201
    await api.client.delete(f"{PHOTOS}/{photo}", headers=ravi)
    assert len(await photos(api, asha)) == 1


async def test_two_workers_finishing_at_once_leave_one_photo(api: Api) -> None:
    headers = await signed_in(api)
    upload_id = await pending_photo(api, headers, str(uuid.uuid4()))

    await asyncio.gather(run_check(api, upload_id), run_check(api, upload_id))

    assert len(await photos(api, headers)) == 1
    assert len(stored(api)) == 2  # the photo and its thumbnail


class ActsDuring(MemoryStorage):
    """Runs `act` once, in the middle of the worker's check: at its first read or write."""

    def __init__(self, api: Api, step: str, act: Any) -> None:
        super().__init__()
        self.objects = api.storage.objects
        self.step, self.act = step, act

    async def run(self, step: str) -> None:
        if step == self.step:
            self.step = ""
            await self.act()

    async def read(self, key: str) -> bytes:
        data = await super().read(key)
        await self.run("read")
        return data

    async def write(self, key: str, data: bytes, content_type: str) -> None:
        await super().write(key, data, content_type)
        await self.run("write")


async def test_starting_while_the_worker_saves_waits_and_finds_the_photo(api: Api) -> None:
    headers = await signed_in(api)
    photo = str(uuid.uuid4())
    upload_id = await pending_photo(api, headers, photo)
    starts: list[asyncio.Task[Response]] = []

    async def start_again() -> None:
        starts.append(asyncio.create_task(start(api, headers, photo)))
        await wait_until_blocked_on(api, "media_uploads")

    await run_check(api, upload_id, storage=ActsDuring(api, "write", start_again))
    again = await starts[0]

    assert (again.status_code, again.json()["status"]) == (200, "ready")
    assert await count_uploads(api) == 1


async def test_a_retry_after_a_half_written_photo_leaves_no_orphan_file(api: Api) -> None:
    headers = await signed_in(api)
    upload_id = await pending_photo(api, headers, str(uuid.uuid4()))

    async def fail() -> None:
        raise TimeoutError

    with pytest.raises(Retry):
        await run_check(api, upload_id, storage=ActsDuring(api, "write", fail))
    assert len(stored(api)) == 1
    await run_check(api, upload_id, job_try=2)

    assert len(await photos(api, headers)) == 1
    assert len(stored(api)) == 2


# --- deleting by the phone's id ---


@pytest.mark.parametrize("forgotten", [False, True])
async def test_deleting_a_kept_photo(api: Api, forgotten: bool) -> None:
    headers = await signed_in(api)
    photo = str(uuid.uuid4())
    await kept_photo(api, headers, photo)
    if forgotten:
        await forget_uploads(api)

    answers = [await api.client.delete(f"{PHOTOS}/{photo}", headers=headers) for _ in range(2)]

    assert [answer.status_code for answer in answers] == [204, 204]
    assert await photos(api, headers) == []
    assert api.storage.objects == {}


async def test_deleting_while_the_phone_still_sends_the_file(api: Api) -> None:
    headers = await signed_in(api)
    photo = str(uuid.uuid4())
    upload_id = (await start(api, headers, photo)).json()["id"]

    deleted = await api.client.delete(f"{PHOTOS}/{photo}", headers=headers)
    late = await put_and_complete(api, headers, upload_id)
    await run_check(api, upload_id)

    assert (deleted.status_code, late.status_code) == (204, 404)
    assert await photos(api, headers) == []
    assert stored(api) == []


async def test_deleting_before_the_queued_check_runs(api: Api) -> None:
    headers = await signed_in(api)
    photo = str(uuid.uuid4())
    upload_id = await pending_photo(api, headers, photo)

    deleted = await api.client.delete(f"{PHOTOS}/{photo}", headers=headers)
    assert api.storage.objects == {}  # the private file doesn't wait for the bucket's rule
    await run_check(api, upload_id)

    assert deleted.status_code == 204
    assert await photos(api, headers) == []


async def test_deleting_while_the_file_is_checked(api: Api) -> None:
    headers = await signed_in(api)
    photo = str(uuid.uuid4())
    upload_id = await pending_photo(api, headers, photo)

    async def delete_it() -> None:
        assert (await api.client.delete(f"{PHOTOS}/{photo}", headers=headers)).status_code == 204

    await run_check(api, upload_id, storage=ActsDuring(api, "read", delete_it))

    assert await photos(api, headers) == []
    assert api.storage.objects == {}


async def test_deleting_while_the_worker_saves_waits_and_deletes_the_photo(api: Api) -> None:
    headers = await signed_in(api)
    photo = str(uuid.uuid4())
    upload_id = await pending_photo(api, headers, photo)
    deletes: list[asyncio.Task[Response]] = []

    async def delete_it() -> None:
        deletes.append(asyncio.create_task(api.client.delete(f"{PHOTOS}/{photo}", headers=headers)))
        await wait_until_blocked_on(api, "media_uploads")

    await run_check(api, upload_id, storage=ActsDuring(api, "write", delete_it))

    assert (await deletes[0]).status_code == 204
    assert await photos(api, headers) == []
    assert api.storage.objects == {}


class ThumbnailFails(MemoryStorage):
    """Storage that keeps the photo but never its thumbnail."""

    async def write(self, key: str, data: bytes, content_type: str) -> None:
        if key.endswith("_thumb.webp"):
            raise TimeoutError
        await super().write(key, data, content_type)


async def half_kept_photo(api: Api, headers: dict[str, str], client_uuid: str) -> None:
    """Rejected after three tries, each of which stored the photo but not its thumbnail."""
    upload_id = await pending_photo(api, headers, client_uuid)
    failing = ThumbnailFails()
    failing.objects = api.storage.objects
    for job_try in (1, 2):
        with pytest.raises(Retry):
            await run_check(api, upload_id, job_try=job_try, storage=failing)
    await run_check(api, upload_id, job_try=3, storage=failing)
    assert len(stored(api)) == 1


@pytest.mark.parametrize("kept_later", [False, True])
@pytest.mark.parametrize("forgotten", [False, True])
async def test_a_delete_also_takes_what_a_failed_upload_left(
    api: Api, kept_later: bool, forgotten: bool
) -> None:
    headers = await signed_in(api)
    photo = str(uuid.uuid4())
    await half_kept_photo(api, headers, photo)
    if forgotten:
        await forget_uploads(api)
    if kept_later:
        await kept_photo(api, headers, photo)
        assert len(await photos(api, headers)) == 1

    await api.client.delete(f"{PHOTOS}/{photo}", headers=headers)

    assert await photos(api, headers) == []
    assert stored(api) == []


@pytest.mark.parametrize("sent", [False, True])
async def test_another_persons_start_and_delete_leave_a_running_upload_alone(api: Api, sent: bool) -> None:
    asha, ravi = await signed_in(api), await signed_in(api, "ravi@example.com")
    photo = str(uuid.uuid4())
    upload_id = (await start(api, asha, photo)).json()["id"]
    if sent:
        await put_and_complete(api, asha, upload_id)

    ravis = await start(api, ravi, photo)
    deleted = await api.client.delete(f"{PHOTOS}/{photo}", headers=ravi)
    completed = await put_and_complete(api, asha, upload_id)
    await run_check(api, upload_id)

    assert (ravis.status_code, deleted.status_code, completed.status_code) == (201, 204, 202)
    assert ravis.json()["id"] != upload_id
    assert [kept["client_uuid"] for kept in await photos(api, asha)] == [photo]


async def test_a_photo_without_the_phones_id_is_kept_under_its_own(api: Api) -> None:
    """The column allows an upload without a `client_uuid`."""
    headers = await signed_in(api)
    upload_id = await pending_photo(api, headers, str(uuid.uuid4()))
    async with api.db() as session:
        await session.execute(update(MediaUpload).values(client_uuid=None))
        await session.commit()

    await run_check(api, upload_id)

    [kept] = await photos(api, headers)
    assert kept["client_uuid"] == upload_id
    await api.client.delete(f"{PHOTOS}/{upload_id}", headers=headers)
    assert stored(api) == []


class StartsDuringDelete(MemoryStorage):
    """Starts an upload of the same photo while its delete is removing files."""

    def __init__(self, api: Api, start_again: Any) -> None:
        super().__init__()
        self.objects = api.storage.objects
        self.api, self.start_again = api, start_again
        self.starts: list[asyncio.Task[Response]] = []

    async def delete(self, *keys: str) -> None:
        if not self.starts:
            self.starts.append(asyncio.create_task(self.start_again()))
            await wait_until_blocked_on(self.api, "pg_advisory_xact_lock")
        await super().delete(*keys)


async def test_a_start_waits_for_a_delete_so_it_cant_lose_the_new_files(api: Api) -> None:
    headers = await signed_in(api)
    photo = str(uuid.uuid4())
    await kept_photo(api, headers, photo)
    storage = StartsDuringDelete(api, lambda: start(api, headers, photo))
    api.app.state.storage = storage

    assert (await api.client.delete(f"{PHOTOS}/{photo}", headers=headers)).status_code == 204

    again = await storage.starts[0]
    assert (again.status_code, again.json()["status"]) == (201, "awaiting_upload")


# --- the profile photo ---


async def pending_avatar(api: Api, headers: dict[str, str]) -> str:
    upload_id: str = (await start_avatar(api, headers)).json()["id"]
    await put_and_complete(api, headers, upload_id)
    return upload_id


async def avatar_url(api: Api, headers: dict[str, str]) -> str | None:
    url: str | None = (await api.client.get("/api/v1/me", headers=headers)).json()["profile"]["avatar_url"]
    return url


async def test_an_avatar_deleted_while_its_file_is_checked_stays_deleted(api: Api) -> None:
    headers = await signed_in(api)
    photo = await kept_photo(api, headers, str(uuid.uuid4()))
    upload_id = await pending_avatar(api, headers)

    async def delete_it() -> None:
        assert (await api.client.delete("/api/v1/me/avatar", headers=headers)).status_code == 204

    await run_check(api, upload_id, storage=ActsDuring(api, "read", delete_it))

    assert await avatar_url(api, headers) is None
    assert not any(key.startswith("staging/") for key in api.storage.objects)
    assert len(stored(api)) == 2  # only the progress photo's files
    assert (await api.client.get(f"/api/v1/uploads/{photo}", headers=headers)).status_code == 200


async def test_an_avatar_deleted_while_the_worker_saves_it_is_deleted(api: Api) -> None:
    headers = await signed_in(api)
    upload_id = await pending_avatar(api, headers)
    deletes: list[asyncio.Task[Response]] = []

    async def delete_it() -> None:
        deletes.append(asyncio.create_task(api.client.delete("/api/v1/me/avatar", headers=headers)))
        await wait_until_blocked_on(api, "media_uploads")

    await run_check(api, upload_id, storage=ActsDuring(api, "write", delete_it))

    assert (await deletes[0]).status_code == 204
    assert await avatar_url(api, headers) is None
    assert api.storage.objects == {}


async def test_a_new_avatar_start_cancels_only_that_persons_earlier_one(api: Api) -> None:
    asha, ravi = await signed_in(api), await signed_in(api, "ravi@example.com")
    photo = (await start(api, asha, str(uuid.uuid4()))).json()["id"]
    ravis = await pending_avatar(api, ravi)
    older = await pending_avatar(api, asha)

    too_big = {"content_type": "image/jpeg", "size": 11 * 1024 * 1024}
    refused = await api.client.post(AVATAR_UPLOADS, json=too_big, headers=asha)
    after_refusal = await api.client.get(f"/api/v1/uploads/{older}", headers=asha)
    newer = await start_avatar(api, asha)
    await run_check(api, older)  # its queued check finds nothing to do

    assert (refused.status_code, after_refusal.status_code) == (422, 200)  # a refused start cancels nothing
    assert newer.status_code == 201
    assert (await put_and_complete(api, asha, older)).status_code == 404
    assert await avatar_url(api, asha) is None
    for headers, upload_id in ((asha, photo), (asha, newer.json()["id"]), (ravi, ravis)):
        assert (await api.client.get(f"/api/v1/uploads/{upload_id}", headers=headers)).status_code == 200


async def test_a_cancelled_avatars_file_is_deleted(api: Api) -> None:
    headers = await signed_in(api)
    await pending_avatar(api, headers)

    await start_avatar(api, headers)

    assert api.storage.objects == {}


async def test_the_newer_avatar_wins_over_a_check_that_finishes_after_it(api: Api) -> None:
    headers = await signed_in(api)
    older = await pending_avatar(api, headers)
    newer: list[str] = []

    async def choose_another() -> None:
        newer.append(await pending_avatar(api, headers))
        await run_check(api, newer[0])

    await run_check(api, older, storage=ActsDuring(api, "read", choose_another))

    assert newer[0] in (await avatar_url(api, headers) or "")
    assert len(stored(api)) == 1


async def test_a_new_avatar_start_waits_for_a_check_that_is_saving(api: Api) -> None:
    headers = await signed_in(api)
    older = await pending_avatar(api, headers)
    starts: list[asyncio.Task[str]] = []

    async def choose_another() -> None:
        starts.append(asyncio.create_task(pending_avatar(api, headers)))
        await wait_until_blocked_on(api, "media_uploads")

    await run_check(api, older, storage=ActsDuring(api, "write", choose_another))
    newer = await starts[0]
    await run_check(api, newer)

    assert newer in (await avatar_url(api, headers) or "")
    assert len(stored(api)) == 1


async def test_an_avatar_delete_also_takes_what_a_failed_upload_left(api: Api) -> None:
    headers = await signed_in(api)
    upload_id = await pending_avatar(api, headers)

    async def fail() -> None:
        raise TimeoutError

    await run_check(api, upload_id, job_try=3, storage=ActsDuring(api, "write", fail))
    assert len(stored(api)) == 1
    await forget_uploads(api)
    photo = str(uuid.uuid4())
    await kept_photo(api, headers, photo)

    await api.client.delete("/api/v1/me/avatar", headers=headers)

    assert len(stored(api)) == 2  # the progress photo and its thumbnail


async def test_an_avatar_start_waits_for_a_delete(api: Api) -> None:
    headers = await signed_in(api)
    await pending_avatar(api, headers)
    storage = StartsDuringDelete(api, lambda: start_avatar(api, headers))
    api.app.state.storage = storage

    assert (await api.client.delete("/api/v1/me/avatar", headers=headers)).status_code == 204

    assert (await storage.starts[0]).status_code == 201
    assert await count_uploads(api) == 1


async def test_avatar_starts_at_once_leave_one_upload(api: Api) -> None:
    headers = await signed_in(api)

    answers = await asyncio.gather(*(start_avatar(api, headers) for _ in range(6)))

    assert [answer.status_code for answer in answers] == [201] * 6
    assert await count_uploads(api) == 1


async def test_the_database_refuses_a_second_photo_with_the_same_id(api: Api) -> None:
    """The last line of defence, should the code above ever be wrong."""
    headers = await signed_in(api)
    await kept_photo(api, headers, str(uuid.uuid4()))

    async with api.db() as session:
        photo = (await session.scalars(select(ProgressPhoto))).one()
        values = {column.key: getattr(photo, column.key) for column in ProgressPhoto.__table__.columns}
        session.add(ProgressPhoto(**(values | {"id": uuid.uuid4()})))
        with pytest.raises(IntegrityError, match="uq_progress_photos_user_id_client_uuid"):
            await session.commit()
