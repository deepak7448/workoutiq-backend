"""`GET /v1/catalog` (API.md §6) against the phone's bundled seed files: built from a fresh seed, each list is
the file of the same name in fitzone-design/data, field for field and in the files' order (DECISIONS D-22),
so the phone can swap its bundled JSON for this answer. The bundled files have no videos, so `media` is null
there; an uploaded video's route replaces it (last test)."""

from typing import Any

import pytest

from tests.admin.helpers import staff
from tests.admin.test_media import EXERCISE, any_video_passes
from tests.admin.test_media import upload as media_upload
from tests.conftest import Api
from tests.contract.test_catalogue_seed import read

__all__ = ["any_video_passes"]  # a fixture used by name

pytestmark = pytest.mark.contract

LISTS = ("muscles", "muscle_groups", "exercises", "exercise_muscles", "equipment", "workout_categories")


async def snapshot(api: Api) -> dict[str, Any]:
    response = await api.client.get("/api/v1/catalog")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


@pytest.mark.parametrize("name", LISTS)
async def test_each_list_is_the_bundled_file(catalog_api: Api, name: str) -> None:
    body = await snapshot(catalog_api)

    assert body[name] == read(f"{name}.json")


async def test_it_names_its_version_and_language(catalog_api: Api) -> None:
    meta = (await catalog_api.client.get("/api/v1/meta/catalog")).json()
    body = await snapshot(catalog_api)

    assert set(body) == {"catalog_version", "lang", *LISTS}
    assert (body["catalog_version"], body["lang"]) == (meta["catalog_version"], "en")


@pytest.mark.usefixtures("any_video_passes")
async def test_media_is_the_video_route_once_a_video_is_ready(edited_catalog: Api) -> None:
    """The phone reads `media` as a link relative to the API's origin and plays what it redirects to."""
    api = edited_catalog
    result = await media_upload(api, await staff(api), b"any bytes: the check is faked")
    assert result["status"] == "ready", result

    rows = {row["id"]: row for row in (await snapshot(api))["exercises"]}

    assert rows[EXERCISE]["media"] == f"/api/v1/exercises/{EXERCISE}/video?v=1"
    assert all(row["media"] is None for key, row in rows.items() if key != EXERCISE)
    followed = await api.client.get(rows[EXERCISE]["media"])
    assert followed.status_code == 302
    assert "type=video/mp4" in followed.headers["location"]
