"""An exercise's uploaded video for the phone (API.md §6): `GET /v1/exercises/{exercise_id}/video` redirects
to a short-lived link, and the snapshot's `media` names that route with the video's version."""

from typing import Any

import pytest
from sqlalchemy import update

from app.models.catalogue import Exercise
from tests.admin.helpers import staff
from tests.admin.test_media import EXERCISE, MEDIA, any_video_passes, upload
from tests.conftest import Api
from tests.helpers import error_code

__all__ = ["any_video_passes"]  # a fixture used by name

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("any_video_passes")]

VIDEO = f"/api/v1/exercises/{EXERCISE}/video"


async def uploaded_video(api: Api, headers: dict[str, str]) -> None:
    result = await upload(api, headers, b"any bytes: the check is faked")
    assert result["status"] == "ready", result


async def snapshot(api: Api, headers: dict[str, str] | None = None) -> Any:
    return await api.client.get("/api/v1/catalog", headers=headers or {})


def is_not_found(response: Any) -> bool:
    return bool(response.status_code == 404 and error_code(response) == "not_found")


def media_of(body: dict[str, Any], key: str = EXERCISE) -> str | None:
    found: str | None = next(row["media"] for row in body["exercises"] if row["id"] == key)
    return found


async def test_a_ready_video_redirects_to_a_short_lived_link(edited_catalog: Api) -> None:
    api = edited_catalog
    await uploaded_video(api, await staff(api))

    response = await api.client.get(f"{VIDEO}?v=1")

    assert response.status_code == 302, response.text
    (key,) = [key for key in api.storage.objects if key.startswith("exercises/")]
    assert response.headers["location"] == f"memory://get/{key}?type=video/mp4&expires=900"
    assert response.headers["cache-control"] == "public, max-age=300"


async def test_no_ready_video_is_404(edited_catalog: Api) -> None:
    api = edited_catalog
    admin = await staff(api)

    assert is_not_found(await api.client.get(VIDEO))
    await uploaded_video(api, admin)
    assert (await api.client.delete(f"{MEDIA}/{EXERCISE}/video", headers=admin)).status_code == 200
    assert is_not_found(await api.client.get(VIDEO))
    assert is_not_found(await api.client.get("/api/v1/exercises/no_such_exercise/video"))


async def test_an_unpublished_exercises_video_is_404(edited_catalog: Api) -> None:
    api = edited_catalog
    await uploaded_video(api, await staff(api))
    async with api.db() as db:
        await db.execute(update(Exercise).where(Exercise.key == EXERCISE).values(status="draft"))
        await db.commit()

    assert is_not_found(await api.client.get(VIDEO))


async def test_the_snapshot_names_the_current_video_and_its_etag_follows_it(edited_catalog: Api) -> None:
    api = edited_catalog
    admin = await staff(api)
    before = await snapshot(api)
    assert media_of(before.json()) is None

    await uploaded_video(api, admin)
    first = await snapshot(api, {"If-None-Match": before.headers["etag"]})
    await uploaded_video(api, admin)
    second = await snapshot(api)
    assert (await api.client.delete(f"{MEDIA}/{EXERCISE}/video", headers=admin)).status_code == 200
    removed = await snapshot(api)

    assert first.status_code == 200  # the old ETag no longer matches
    assert media_of(first.json()) == f"{VIDEO}?v=1"
    assert media_of(second.json()) == f"{VIDEO}?v=2"
    assert media_of(removed.json()) is None
    assert len({r.headers["etag"] for r in (before, first, second, removed)}) == 4
    assert all(row["thumbnail"] is None for row in second.json()["exercises"])
