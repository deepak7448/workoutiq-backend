"""The admin's exercise media (API.md §19 `media.*`; DECISIONS D-14, 2026-12-11): an image in one request, a
video presigned PUT → complete → the worker's check; only the re-encoded file is kept, as the slot's next
version."""

import asyncio
import io
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from sqlalchemy import delete, select, text, update

from app.clients.video_encoder import CleanVideo
from app.models.auth import User, UserRole
from app.models.catalogue import MediaFile, MediaUpload
from app.models.configuration import ConfigKey
from app.services.admin import media as media_service
from app.services.uploads import VIDEO_QUEUE, job_id
from app.worker.jobs import uploads as upload_jobs
from app.worker.jobs.purge import purge_expired
from tests.admin.helpers import audit_actions, staff
from tests.conftest import Api
from tests.helpers import error_code, save_config
from tests.integration.test_retention import worker_ctx
from tests.integration.test_uploads import run_check

pytestmark = pytest.mark.integration

MEDIA = "/api/v1/admin/media"
EXERCISE = "flat_bench_press"
FFMPEG = shutil.which("ffmpeg")


def png(size: tuple[int, int] = (800, 600)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (30, 90, 200)).save(out, "PNG")
    return out.getvalue()


def mp4(folder: Path) -> bytes:
    out = folder / "clip.mp4"
    subprocess.run(  # noqa: S603  (fixed arguments)
        [str(FFMPEG), "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10", "-t", "1",
         "-metadata", "title=Studio 4", "-y", str(out)],
        check=True,
    )  # fmt: skip
    return out.read_bytes()


async def put_image(api: Api, headers: dict[str, str], data: bytes, exercise: str = EXERCISE) -> Any:
    return await api.client.put(f"{MEDIA}/{exercise}/image", headers=headers, content=data)


async def start(
    api: Api, headers: dict[str, str], data: bytes, content_type: str = "video/mp4", exercise: str = EXERCISE
) -> Any:
    body = {"content_type": content_type, "size": len(data)}
    return await api.client.post(f"{MEDIA}/{exercise}/video/uploads", headers=headers, json=body)


async def started_upload(api: Api, headers: dict[str, str], data: bytes) -> str:
    """A video upload started, PUT and completed (pending): its id."""
    started = await start(api, headers, data)
    assert started.status_code == 201, started.text
    upload_id = str(started.json()["id"])
    await api.storage.write(f"staging/{upload_id}", data, "video/mp4")
    completed = await api.client.post(f"{MEDIA}/uploads/{upload_id}/complete", headers=headers)
    assert (completed.status_code, completed.json()["status"]) == (202, "pending")
    return upload_id


async def upload(api: Api, headers: dict[str, str], data: bytes) -> dict[str, Any]:
    """The video's three steps, then the worker's check. Returns the final Upload."""
    upload_id = await started_upload(api, headers, data)
    await run_check(api, upload_id)
    result: dict[str, Any] = (await api.client.get(f"{MEDIA}/uploads/{upload_id}", headers=headers)).json()
    return result


@pytest.fixture
def any_video_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    """For tests about what happens around the check (the check itself: tests/unit/test_video.py)."""

    async def passed(*_: Any) -> CleanVideo:
        return CleanVideo(b"clean", 320, 240, 1.0)

    monkeypatch.setattr(media_service, "checked_video", passed)


async def slot(api: Api, headers: dict[str, str], kind: str = "image") -> dict[str, Any]:
    row = (await api.client.get(f"{MEDIA}/{EXERCISE}", headers=headers)).json()
    found: dict[str, Any] = row["media"][kind]
    return found


async def catalog_version(api: Api) -> int:
    version: int = (await api.client.get("/api/v1/meta/catalog")).json()["catalog_version"]
    return version


async def test_each_upload_is_kept_re_encoded_as_the_slots_next_version(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    before = await catalog_version(api)
    assert (await api.client.get(f"/api/v1/exercises/{EXERCISE}")).json()["media_status"] == "pending"

    first = await put_image(api, editor, png())
    second = await put_image(api, editor, png((900, 700)))

    assert (first.status_code, second.status_code) == (200, 200), first.text
    assert second.json()["media"]["image"] == await slot(api, editor)
    image = await slot(api, editor)
    assert image["status"] == "ready"
    assert image["current"]["version"] == 2
    assert image["current"]["file_name"] == f"{EXERCISE}_image_v2.webp"
    assert [f["version"] for f in image["history"]] == [1]
    kept = [data for key, data in api.storage.objects.items() if key.startswith("exercises/")]
    assert len(kept) == 2
    assert all(Image.open(io.BytesIO(data)).format == "WEBP" for data in kept)
    assert not any(key.startswith("staging/") for key in api.storage.objects)
    assert (await api.client.get(f"/api/v1/exercises/{EXERCISE}")).json()["media_status"] == "ready"
    assert await catalog_version(api) == before + 2
    assert [row[:2] for row in await audit_actions(api)] == [
        ("media.upload", "media"),
        ("media.upload", "media"),
    ]


async def test_a_refused_file_marks_an_empty_slot_failed_but_never_a_ready_one(edited_catalog: Api) -> None:
    api = edited_catalog
    admin = await staff(api)

    small = await put_image(api, admin, png((800, 500)))  # shorter side under 600 px
    text = await put_image(api, admin, b"<svg onload=alert(1)>" * 40)

    assert (small.status_code, error_code(small)) == (422, "image_too_small")
    assert error_code(text) == "file_type_not_allowed"
    assert (await slot(api, admin))["status"] == "failed"
    assert (await api.client.get(f"/api/v1/exercises/{EXERCISE}")).json()["media_status"] == "failed"
    assert not any(key.startswith(("exercises/", "staging/")) for key in api.storage.objects)

    await put_image(api, admin, png())
    await put_image(api, admin, png((800, 500)))

    assert (await slot(api, admin))["status"] == "ready"
    assert [row[0] for row in await audit_actions(api)] == ["media.upload"]  # refusals change no content


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg is not installed")
async def test_a_video_is_kept_as_mp4_without_metadata(edited_catalog: Api, tmp_path: Path) -> None:
    api = edited_catalog
    admin = await staff(api)

    result = await upload(api, admin, mp4(tmp_path))

    assert result["status"] == "ready", result
    video = await slot(api, admin, "video")
    assert video["current"]["file_name"] == f"{EXERCISE}_video_v1.mp4"
    (data,) = [data for key, data in api.storage.objects.items() if key.startswith("exercises/")]
    assert data[4:8] == b"ftyp"
    assert b"Studio 4" not in data
    async with api.db() as db:
        file = await db.scalar(select(MediaFile))
        assert file is not None
        assert (file.content_type, file.width_px, file.height_px) == ("video/mp4", 320, 240)
        assert 0.9 <= float(file.duration_s or 0) <= 1.1


async def test_an_image_over_the_limit_or_for_no_exercise_is_refused(edited_catalog: Api) -> None:
    api = edited_catalog
    admin = await staff(api)

    over_the_ceiling = await put_image(api, admin, b"x" * (5 * 2**20 + 1))
    limits = {"photo_max_mb": 5, "max_photos_total": 1000, "image_max_mb": 1, "image_min_px": 600}
    await save_config(api, ConfigKey.UPLOADS, limits | {"video_max_mb": 100, "video_max_s": 60})
    over_the_setting = await put_image(api, admin, b"x" * (2**20 + 1))
    unknown = await put_image(api, admin, png(), exercise="no_such_exercise")

    assert (over_the_ceiling.status_code, error_code(over_the_ceiling)) == (413, "payload_too_large")
    assert (over_the_setting.status_code, error_code(over_the_setting)) == (422, "file_too_large")
    assert unknown.status_code == 404
    assert api.storage.objects == {}


async def test_only_staff_who_may_upload_can_send_an_image(edited_catalog: Api) -> None:
    api = edited_catalog
    support = await staff(api, "support")  # may only view media

    assert (await put_image(api, support, png())).status_code == 403
    assert (await put_image(api, {}, png())).status_code == 401
    assert api.storage.objects == {}


async def test_an_image_isnt_kept_when_storage_is_down(
    edited_catalog: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = edited_catalog
    admin = await staff(api)

    async def down(*_: Any) -> None:
        raise RuntimeError("storage is down")

    with monkeypatch.context() as patched:
        patched.setattr(api.storage, "write", down)
        failed = await put_image(api, admin, png())
    again = await put_image(api, admin, png())

    assert (failed.status_code, error_code(failed)) == (503, "upload_failed")
    assert again.json()["media"]["image"]["current"]["version"] == 1


async def test_an_image_whose_row_isnt_saved_leaves_no_file(
    edited_catalog: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = edited_catalog
    admin = await staff(api)

    async def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("no row")

    monkeypatch.setattr("app.repositories.media.add_file", broken)

    assert (await put_image(api, admin, png())).status_code == 503
    assert api.storage.objects == {}


async def test_the_video_start_checks_the_type_and_the_size_in_force(edited_catalog: Api) -> None:
    api = edited_catalog
    admin = await staff(api)

    wrong_type = await start(api, admin, b"x", "image/png")
    too_big = await api.client.post(
        f"{MEDIA}/{EXERCISE}/video/uploads",
        headers=admin,
        json={"content_type": "video/mp4", "size": 100 * 2**20 + 1},
    )
    unknown = await start(api, admin, b"x", exercise="no_such_exercise")

    assert wrong_type.json()["error"]["fields"]["content_type"]["key"] == "errors.field_invalid"
    assert too_big.json()["error"]["fields"]["size"] == {
        "key": "errors.too_large",
        "params": {"max": 100 * 2**20},
    }
    assert unknown.status_code == 404


async def test_remove_empties_the_slot_and_keeps_its_history(edited_catalog: Api) -> None:
    api = edited_catalog
    admin = await staff(api)
    await put_image(api, admin, png())

    removed = await api.client.delete(f"{MEDIA}/{EXERCISE}/image", headers=admin)

    image = removed.json()["media"]["image"]
    assert (image["status"], image["current"]) == ("pending", None)
    assert [f["version"] for f in image["history"]] == [1]
    assert (await put_image(api, admin, png())).json()["media"]["image"]["current"][
        "version"
    ] == 2  # numbers never reused
    assert [row[0] for row in await audit_actions(api)] == ["media.upload", "media.delete", "media.upload"]


async def test_the_list_pages_every_live_exercise(edited_catalog: Api) -> None:
    api = edited_catalog
    support = await staff(api, "support")

    page = (await api.client.get(MEDIA, headers=support, params={"limit": 2})).json()

    assert len(page["items"]) == 2
    assert page["total"] > 2
    assert page["next_cursor"]
    assert page["items"][0]["media"]["video"] == {"status": "pending", "current": None, "history": []}


@pytest.mark.usefixtures("any_video_passes")
async def test_the_summary_counts_the_listed_exercises_and_their_ready_slots(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    listed = (await api.client.get(MEDIA, headers=editor, params={"limit": 1})).json()["total"]

    async def summary() -> tuple[int, int, int]:
        response = await api.client.get(f"{MEDIA}/summary", headers=editor)
        assert response.status_code == 200, response.text
        body = response.json()
        return body["total"], body["images_ready"], body["videos_ready"]

    before = await summary()
    assert (await put_image(api, editor, png())).status_code == 200
    with_image = await summary()
    assert (await upload(api, editor, b"video"))["status"] == "ready"

    assert (before, with_image, await summary()) == ((listed, 0, 0), (listed, 1, 0), (listed, 1, 1))


async def test_the_summary_needs_media_view(edited_catalog: Api) -> None:
    """Every role in the matrix may view media: take it away here."""
    api = edited_catalog
    support = await staff(api, "support")
    api.app.state.rbac["support"]["media"] = set()

    assert (await api.client.get(f"{MEDIA}/summary", headers=support)).status_code == 403


async def test_an_upload_is_its_uploaders_and_its_screens_only(edited_catalog: Api) -> None:
    api = edited_catalog
    first = await staff(api, "content_editor", "first@example.com")
    started = (await start(api, first, b"x")).json()
    other = await staff(api, "admin", "other@example.com")

    assert (await api.client.get(f"{MEDIA}/uploads/{started['id']}", headers=other)).status_code == 404
    # A photo's poll route serves only photos, even to the uploader.
    assert (await api.client.get(f"/api/v1/uploads/{started['id']}", headers=first)).status_code == 404


@pytest.mark.parametrize(
    "lost_access",
    [
        delete(UserRole),
        update(User).values(status="suspended"),
        update(UserRole).values(role="support"),  # support may only view media
    ],
    ids=["not_staff", "suspended", "no_permission"],
)
@pytest.mark.usefixtures("any_video_passes")
async def test_a_file_from_someone_who_lost_access_is_dropped(edited_catalog: Api, lost_access: Any) -> None:
    """User decision 2026-12-11: checked under the row lock, just before the file would be kept."""
    api = edited_catalog
    editor = await staff(api, "content_editor")
    upload_id = await started_upload(api, editor, b"video")
    async with api.db() as db:
        await db.execute(lost_access)
        await db.commit()

    await run_check(api, upload_id)

    async with api.db() as db:
        assert await db.scalar(select(MediaUpload.reason)) == "forbidden"
    admin = await staff(api, "admin", "boss@example.com")
    assert (await slot(api, admin, "video"))["status"] == "pending"
    assert not any(key.startswith("exercises/") for key in api.storage.objects)


async def test_no_transaction_or_lock_is_held_while_the_file_is_checked(
    edited_catalog: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A video check takes minutes: the row is read and the transaction ended before it, and locked again
    only to write the outcome."""
    api = edited_catalog
    editor = await staff(api, "content_editor")
    upload_id = await started_upload(api, editor, b"video")
    seen: list[int] = []

    async def checked_while_watching(*args: Any, **kwargs: Any) -> Any:
        async with api.app.state.engine.connect() as other:
            idle = await other.scalar(
                text(
                    "SELECT count(*) FROM pg_stat_activity"
                    " WHERE datname = current_database() AND state LIKE 'idle in transaction%'"
                )
            )
            # Fails at once if the worker still held the row.
            await other.execute(text("SELECT id FROM media_uploads FOR UPDATE NOWAIT"))
            await other.rollback()
        seen.append(idle)
        return CleanVideo(b"clean", 320, 240, 1.0)

    monkeypatch.setattr(media_service, "checked_video", checked_while_watching)

    await run_check(api, upload_id)

    assert seen == [0]
    assert (await slot(api, editor, "video"))["status"] == "ready"


async def test_a_check_out_of_time_rejects_the_upload_and_marks_the_empty_slot_failed(
    edited_catalog: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check's own time limit (a little under arq's job timeout): the admin must not poll `pending` for
    ever."""
    api = edited_catalog
    editor = await staff(api, "content_editor")
    upload_id = await started_upload(api, editor, b"video")

    async def endless(*_: Any) -> list[str]:
        await asyncio.sleep(30)
        return []

    monkeypatch.setitem(upload_jobs.CHECKS, "exercise_video", endless)

    async with asyncio.timeout(5):  # not the sleep's 30 s
        await run_check(api, upload_id, time_limit_s=0.2)

    upload = (await api.client.get(f"{MEDIA}/uploads/{upload_id}", headers=editor)).json()
    assert (upload["status"], upload["reason"]) == ("rejected", "upload_failed")
    assert (await slot(api, editor, "video"))["status"] == "failed"


@pytest.mark.usefixtures("any_video_passes")
async def test_a_worker_stopping_leaves_the_upload_pending_for_arqs_re_run(
    edited_catalog: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deploy: arq cancels the running job and runs it again after the restart."""
    api = edited_catalog
    editor = await staff(api, "content_editor")
    upload_id = await started_upload(api, editor, b"video")
    real = upload_jobs.CHECKS["exercise_video"]
    started = asyncio.Event()

    async def endless(*_: Any) -> list[str]:
        started.set()
        await asyncio.sleep(30)
        return []

    monkeypatch.setitem(upload_jobs.CHECKS, "exercise_video", endless)
    job = asyncio.create_task(run_check(api, upload_id))
    async with asyncio.timeout(5):
        await started.wait()
    job.cancel()  # what arq's signal handler does to every running job
    with pytest.raises(asyncio.CancelledError):
        await job
    pending = (await api.client.get(f"{MEDIA}/uploads/{upload_id}", headers=editor)).json()
    monkeypatch.setitem(upload_jobs.CHECKS, "exercise_video", real)
    await run_check(api, upload_id, job_try=2)  # arq's re-run

    done = (await api.client.get(f"{MEDIA}/uploads/{upload_id}", headers=editor)).json()
    assert pending["status"] == "pending"
    assert done["status"] == "ready"
    assert (await slot(api, editor, "video"))["status"] == "ready"


async def test_videos_are_refused_where_jobs_run_in_the_api_without_an_encoder(edited_catalog: Api) -> None:
    """JOBS_MODE=inline: the API process has no ffmpeg; images still go through (ARCHITECTURE §10.2)."""
    api = edited_catalog
    editor = await staff(api, "content_editor")
    inline = api.app.state.settings.model_copy(update={"jobs_mode": "inline"})
    api.app.state.settings = inline

    refused = await start(api, editor, b"x" * 100)
    image = await put_image(api, editor, png())
    api.app.state.settings = inline.model_copy(update={"video_encoder_url": "http://encoder.internal:8080"})
    with_encoder = await start(api, editor, b"x" * 100)

    assert (refused.status_code, refused.json()["error"]["code"]) == (503, "video_uploads_off")
    assert (image.status_code, with_encoder.status_code) == (200, 201)


async def test_videos_are_checked_on_their_own_queue(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")

    upload_id = await started_upload(api, editor, b"x" * 100)

    redis = api.app.state.redis
    assert await redis.zrange(VIDEO_QUEUE, 0, -1) == [job_id(uuid.UUID(upload_id)).encode()]
    assert await redis.zcard("arq:queue") == 0


async def test_a_video_check_still_pending_after_an_hour_is_rejected_by_the_nightly_sweep(
    edited_catalog: Api,
) -> None:
    """Admin sign-in review R3: a lost check job must not leave the admin polling `pending` for good."""
    api = edited_catalog
    editor = await staff(api, "content_editor")
    upload_id = await started_upload(api, editor, b"video")

    await purge_expired(worker_ctx(api))  # queued just now: the job may still run
    fresh = (await api.client.get(f"{MEDIA}/uploads/{upload_id}", headers=editor)).json()
    async with api.db() as db:
        an_hour_ago = text("now() - interval '1 hour 1 minute'")
        await db.execute(update(MediaUpload).values(updated_at=an_hour_ago))
        await db.commit()
    await purge_expired(worker_ctx(api))

    upload = (await api.client.get(f"{MEDIA}/uploads/{upload_id}", headers=editor)).json()
    assert fresh["status"] == "pending"
    assert (upload["status"], upload["reason"]) == ("rejected", "upload_failed")
    assert (await slot(api, editor, "video"))["status"] == "failed"
