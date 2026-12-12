"""The shared upload pipeline on progress photos and the avatar (ARCHITECTURE §11a; user rule 2026-12-10):
only the sniffed bytes decide; every kept file is re-encoded, metadata-free and checked for hidden content."""

import copy
import io
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from arq import Retry
from PIL import Image
from sqlalchemy import update

from app.models.body import ProgressPhoto
from app.models.catalogue import MediaUpload
from app.models.configuration import ConfigKey
from app.schemas.meta import CONFIG_DEFAULTS
from app.worker.jobs.uploads import process_upload
from tests.conftest import Api
from tests.fakes import MemoryStorage
from tests.helpers import bearer, error_code, save_config, sign_up, signed_in

pytestmark = pytest.mark.integration

PHOTOS = "/api/v1/progress-photos"
GPS_IFD = 0x8825
CAMERA_MAKE = 0x010F


def image_bytes(kind: str = "JPEG", size: tuple[int, int] = (64, 48), **save: Any) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (200, 40, 40)).save(out, kind, **save)
    return out.getvalue()


def jpeg_with_gps() -> bytes:
    exif = Image.Exif()
    exif[CAMERA_MAKE] = "PhoneCam"
    exif[GPS_IFD] = {1: "N", 2: (19.0, 4.0, 0.0), 3: "E", 4: (72.0, 52.0, 0.0)}
    return image_bytes(exif=exif.tobytes())


async def start(
    api: Api, headers: dict[str, str], size: int, content_type: str = "image/jpeg"
) -> dict[str, Any]:
    body = {"taken_on": "2026-12-03", "content_type": content_type, "size": size}
    response = await api.client.post(f"{PHOTOS}/uploads", json=body, headers=headers)
    assert response.status_code == 201, response.json()
    upload: dict[str, Any] = response.json()
    return upload


async def run_check(
    api: Api, upload_id: str, job_try: int = 1, storage: Any = None, time_limit_s: float = 60
) -> None:
    """The worker's job, run here instead of by arq."""
    ctx = {
        "sessionmaker": api.app.state.sessionmaker,
        "storage": storage or api.storage,
        "configuration": api.app.state.configuration,
        "rbac": api.app.state.rbac,
        "job_try": job_try,
        "upload_time_limit_s": time_limit_s,
    }
    await process_upload(ctx, upload_id)


async def upload(
    api: Api, headers: dict[str, str], data: bytes, content_type: str = "image/jpeg"
) -> dict[str, Any]:
    """The phone's three steps (start, PUT, complete), then the worker's check. Returns the final Upload."""
    started = await start(api, headers, len(data), content_type)
    await api.storage.write(f"staging/{started['id']}", data, content_type)
    completed = await api.client.post(f"/api/v1/uploads/{started['id']}/complete", headers=headers)
    assert (completed.status_code, completed.json()["status"]) == (202, "pending")
    await run_check(api, started["id"])
    result: dict[str, Any] = (
        await api.client.get(f"/api/v1/uploads/{started['id']}", headers=headers)
    ).json()
    return result


def stored(api: Api) -> list[bytes]:
    return [data for key, data in api.storage.objects.items() if key.startswith("users/")]


async def test_a_photo_is_kept_re_encoded_without_exif_or_gps(api: Api) -> None:
    headers = await signed_in(api)
    original = jpeg_with_gps()
    assert Image.open(io.BytesIO(original)).getexif().get(CAMERA_MAKE) == "PhoneCam"

    result = await upload(api, headers, original)

    assert result["status"] == "ready"
    assert result["upload_url"] is None
    photos = (await api.client.get(PHOTOS, headers=headers)).json()["items"]
    assert [p["id"] for p in photos] == [result["result"]["photo_id"]]
    assert photos[0]["url"].endswith("type=image/webp&expires=300")
    files = stored(api)
    assert len(files) == 2  # the photo and its thumbnail; the staging upload is gone
    assert not any(key.startswith("staging/") for key in api.storage.objects)
    for data in files:
        kept = Image.open(io.BytesIO(data))
        assert kept.format == "WEBP"
        assert not kept.getexif()
        assert {"exif", "xmp", "icc_profile"}.isdisjoint(kept.info)
        assert b"PhoneCam" not in data


async def test_new_uploads_use_the_image_sizes_in_force(api: Api) -> None:
    headers = await signed_in(api)
    sizes = {"photo_max_side": 1024, "thumb_side": 200, "avatar_side": 256, "webp_quality": 60}
    await save_config(api, ConfigKey.IMAGE_SIZES, sizes)

    result = await upload(api, headers, image_bytes(size=(3000, 1500)))

    assert result["status"] == "ready"
    photo, thumb = sorted((Image.open(io.BytesIO(data)) for data in stored(api)), key=lambda i: -i.width)
    assert (photo.size, thumb.size) == ((1024, 512), (200, 100))


async def test_a_bad_saved_image_size_keeps_the_default(api: Api) -> None:
    headers = await signed_in(api)
    await save_config(
        api,
        ConfigKey.IMAGE_SIZES,
        {"photo_max_side": 9000, "thumb_side": 400, "avatar_side": 512, "webp_quality": 85},
    )

    await upload(api, headers, image_bytes(size=(3000, 1500)))

    assert max(Image.open(io.BytesIO(data)).width for data in stored(api)) == 2048


async def test_the_photo_size_limit_is_an_admin_setting(api: Api) -> None:
    headers = await signed_in(api)
    await save_config(api, ConfigKey.UPLOADS, {"photo_max_mb": 1, "max_photos_total": 1000})
    body = {"taken_on": "2026-12-03", "content_type": "image/jpeg", "size": 1024 * 1024 + 1}

    response = await api.client.post(f"{PHOTOS}/uploads", json=body, headers=headers)

    assert response.status_code == 422
    assert response.json()["error"]["fields"] == {
        "size": {"key": "errors.too_large", "params": {"max": 1024 * 1024}}
    }


async def test_the_presigned_put_is_bound_to_type_and_size(api: Api) -> None:
    headers = await signed_in(api)

    started = await start(api, headers, 1234, "image/png")
    too_big = await api.client.post(
        f"{PHOTOS}/uploads",
        json={"taken_on": "2026-12-03", "content_type": "image/jpeg", "size": 10 * 1024 * 1024 + 1},
        headers=headers,
    )
    named = await api.client.post(
        f"{PHOTOS}/uploads",
        json={"taken_on": "2026-12-03", "content_type": "image/svg+xml", "size": 10},
        headers=headers,
    )

    assert started["upload_headers"] == {"Content-Type": "image/png", "Content-Length": "1234"}
    assert started["status"] == "awaiting_upload"
    assert too_big.status_code == 422
    assert named.status_code == 422


async def test_a_real_png_is_accepted_whatever_the_client_calls_it(api: Api) -> None:
    headers = await signed_in(api)

    result = await upload(api, headers, image_bytes("PNG"), content_type="image/jpeg")

    assert result["status"] == "ready"


async def test_a_refused_file_leaves_nothing_behind(api: Api) -> None:
    headers = await signed_in(api)

    html = await upload(api, headers, b"<!DOCTYPE html><html><script>alert(1)</script></html>")
    polyglot = await upload(api, headers, image_bytes() + b"PK\x03\x04hidden.zip" + bytes(64))

    assert (html["status"], html["reason"]) == ("rejected", "file_type_not_allowed")
    assert (polyglot["status"], polyglot["reason"]) == ("rejected", "file_has_hidden_content")
    assert api.storage.objects == {}
    assert (await api.client.get(PHOTOS, headers=headers)).json()["items"] == []


async def test_a_file_over_the_limit_or_never_uploaded_is_refused(api: Api) -> None:
    headers = await signed_in(api)
    started = await start(api, headers, 1000)
    await api.storage.write(f"staging/{started['id']}", b"\xff" * (10 * 1024 * 1024 + 1), "image/jpeg")
    await api.client.post(f"/api/v1/uploads/{started['id']}/complete", headers=headers)
    await run_check(api, started["id"])
    never = await start(api, headers, 1000)
    await api.client.post(f"/api/v1/uploads/{never['id']}/complete", headers=headers)
    await run_check(api, never["id"])

    too_large = (await api.client.get(f"/api/v1/uploads/{started['id']}", headers=headers)).json()
    missing = (await api.client.get(f"/api/v1/uploads/{never['id']}", headers=headers)).json()

    assert too_large["reason"] == "file_too_large"
    assert missing["reason"] == "file_unreadable"


async def test_a_late_complete_expires_the_upload(api: Api) -> None:
    headers = await signed_in(api)
    started = await start(api, headers, 100)
    async with api.db() as session:
        expired_at = datetime.now(UTC) - timedelta(minutes=1)
        await session.execute(
            update(MediaUpload)
            .where(MediaUpload.id == uuid.UUID(started["id"]))
            .values(expires_at=expired_at)
        )
        await session.commit()

    response = await api.client.post(f"/api/v1/uploads/{started['id']}/complete", headers=headers)

    assert response.json()["status"] == "expired"


async def test_another_person_gets_404_and_deletes_nothing(api: Api) -> None:
    asha = await signed_in(api)
    ravi = await signed_in(api, "ravi@example.com")
    result = await upload(api, asha, image_bytes())
    pending = await start(api, asha, 100)
    photo_id = result["result"]["photo_id"]

    responses = [
        await api.client.get(f"/api/v1/uploads/{result['id']}", headers=ravi),
        await api.client.post(f"/api/v1/uploads/{pending['id']}/complete", headers=ravi),
        await api.client.delete(f"{PHOTOS}/{photo_id}", headers=ravi),
    ]

    assert [(r.status_code, error_code(r)) for r in responses[:2]] == [(404, "not_found")] * 2
    assert responses[2].status_code == 204  # a sync delete never 404s; Asha's photo stays
    assert (await api.client.get(PHOTOS, headers=ravi)).json()["items"] == []
    assert len((await api.client.get(PHOTOS, headers=asha)).json()["items"]) == 1
    assert len(stored(api)) == 2


async def test_deleting_a_photo_deletes_its_files(api: Api) -> None:
    headers = await signed_in(api)
    result = await upload(api, headers, image_bytes())

    deleted = await api.client.delete(f"{PHOTOS}/{result['result']['photo_id']}", headers=headers)

    assert deleted.status_code == 204
    assert stored(api) == []


async def test_the_avatar_is_re_encoded_shown_and_deleted(api: Api) -> None:
    headers = await signed_in(api)
    data = image_bytes(size=(1200, 900))
    started = (
        await api.client.post(
            "/api/v1/me/avatar/uploads",
            json={"content_type": "image/jpeg", "size": len(data)},
            headers=headers,
        )
    ).json()
    await api.storage.write(f"staging/{started['id']}", data, "image/jpeg")
    await api.client.post(f"/api/v1/uploads/{started['id']}/complete", headers=headers)
    await run_check(api, started["id"])

    profile = (await api.client.get("/api/v1/me", headers=headers)).json()["profile"]
    (avatar,) = stored(api)
    deleted = await api.client.delete("/api/v1/me/avatar", headers=headers)

    assert profile["avatar_url"].startswith("memory://get/users/")
    assert max(Image.open(io.BytesIO(avatar)).size) == 512
    assert deleted.status_code == 204
    assert stored(api) == []
    assert (await api.client.get("/api/v1/me", headers=headers)).json()["profile"]["avatar_url"] is None


AVATAR_UPLOADS = "/api/v1/me/avatar/uploads"


async def start_avatar(api: Api, headers: dict[str, str]) -> Any:
    body = {"content_type": "image/jpeg", "size": 1000}
    return await api.client.post(AVATAR_UPLOADS, json=body, headers=headers)


async def test_new_photos_per_day_are_capped_but_avatars_are_not(api: Api) -> None:
    headers = await signed_in(api)
    limits = copy.deepcopy(cast(dict[str, Any], CONFIG_DEFAULTS[ConfigKey.LIMITS]))
    limits["daily"]["new_photos"] = 5
    await save_config(api, ConfigKey.LIMITS, limits)
    body = {"taken_on": "2026-12-03", "content_type": "image/jpeg", "size": 1000}

    starts = [await api.client.post(f"{PHOTOS}/uploads", json=body, headers=headers) for _ in range(6)]
    avatar = await start_avatar(api, headers)

    assert [r.status_code for r in starts] == [201] * 5 + [429]
    assert error_code(starts[-1]) == "rate_limited"
    assert int(starts[-1].headers["Retry-After"]) > 0
    assert avatar.status_code == 201


async def test_the_total_photo_cap_is_422_and_avatars_dont_count(api: Api) -> None:
    signed = await sign_up(api, "asha@example.com")
    headers = bearer(signed["tokens"])
    await save_config(api, ConfigKey.UPLOADS, {"photo_max_mb": 10, "max_photos_total": 100})
    async with api.db() as session:
        for n in range(100):
            session.add(
                ProgressPhoto(
                    user_id=uuid.UUID(signed["user"]["id"]),
                    taken_on=datetime(2026, 12, 3).date(),
                    object_key=f"users/x/photos/{n}.webp",
                    thumb_object_key=f"users/x/photos/{n}_thumb.webp",
                    width_px=10,
                    height_px=10,
                    size_bytes=10,
                )
            )
        await session.commit()
    body = {"taken_on": "2026-12-03", "content_type": "image/jpeg", "size": 1000}

    refused = await api.client.post(f"{PHOTOS}/uploads", json=body, headers=headers)
    avatar = await start_avatar(api, headers)

    assert (refused.status_code, error_code(refused)) == (422, "photo_limit_reached")
    assert avatar.status_code == 201


class FailingStorage(MemoryStorage):
    """Storage that is down: every read fails, like a timeout."""

    async def read(self, key: str) -> bytes:
        raise TimeoutError


async def test_a_storage_failure_is_retried_then_the_upload_is_rejected(api: Api) -> None:
    headers = await signed_in(api)
    started = await start(api, headers, len(image_bytes()))
    await api.storage.write(f"staging/{started['id']}", image_bytes(), "image/jpeg")
    await api.client.post(f"/api/v1/uploads/{started['id']}/complete", headers=headers)
    down = FailingStorage()
    down.objects = api.storage.objects

    with pytest.raises(Retry) as first:
        await run_check(api, started["id"], job_try=1, storage=down)
    pending = (await api.client.get(f"/api/v1/uploads/{started['id']}", headers=headers)).json()
    await run_check(api, started["id"], job_try=3, storage=down)  # the last try
    failed = (await api.client.get(f"/api/v1/uploads/{started['id']}", headers=headers)).json()

    assert first.value.defer_score == 10_000  # 10 s, in ms
    assert pending["status"] == "pending"
    assert (failed["status"], failed["reason"]) == ("rejected", "upload_failed")


async def test_a_retry_after_a_failure_finishes_the_upload(api: Api) -> None:
    headers = await signed_in(api)
    started = await start(api, headers, len(image_bytes()))
    await api.storage.write(f"staging/{started['id']}", image_bytes(), "image/jpeg")
    await api.client.post(f"/api/v1/uploads/{started['id']}/complete", headers=headers)
    down = FailingStorage()
    down.objects = api.storage.objects

    with pytest.raises(Retry):
        await run_check(api, started["id"], job_try=1, storage=down)
    await run_check(api, started["id"], job_try=2)

    done = (await api.client.get(f"/api/v1/uploads/{started['id']}", headers=headers)).json()
    assert done["status"] == "ready"


class UndeletableStorage(MemoryStorage):
    async def delete(self, *keys: str) -> None:
        raise TimeoutError


async def test_a_failed_cleanup_after_the_commit_keeps_the_photo(api: Api) -> None:
    """Files go only after the commit; a staging file left behind expires with the bucket rule."""
    headers = await signed_in(api)
    started = await start(api, headers, len(image_bytes()))
    await api.storage.write(f"staging/{started['id']}", image_bytes(), "image/jpeg")
    await api.client.post(f"/api/v1/uploads/{started['id']}/complete", headers=headers)
    stuck = UndeletableStorage()
    stuck.objects = api.storage.objects

    await run_check(api, started["id"], storage=stuck)

    done = (await api.client.get(f"/api/v1/uploads/{started['id']}", headers=headers)).json()
    assert done["status"] == "ready"
    assert len((await api.client.get(PHOTOS, headers=headers)).json()["items"]) == 1


async def test_a_new_avatar_replaces_the_old_file(api: Api) -> None:
    headers = await signed_in(api)
    for _ in range(2):
        started = (await start_avatar(api, headers)).json()
        await api.storage.write(f"staging/{started['id']}", image_bytes(), "image/jpeg")
        await api.client.post(f"/api/v1/uploads/{started['id']}/complete", headers=headers)
        await run_check(api, started["id"])

    assert len(stored(api)) == 1
