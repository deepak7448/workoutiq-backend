"""`GET /v1/catalog` (API.md §6) against the phone's bundled seed files: built from a fresh seed, each list is
the file of the same name in fitzone-design/data, field for field and in the files' order (DECISIONS D-22),
so the phone can swap its bundled JSON for this answer."""

from typing import Any

import pytest

from tests.conftest import Api
from tests.contract.test_catalogue_seed import read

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
