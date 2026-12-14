"""`GET /v1/catalog` (API.md §6) against the phone's bundled seed files: built from a fresh seed, each list is
the file of the same name, field for field, in English (fitzone-design/data) and Hindi (the phone's merged
documents, workoutiq-mobile/assets/data/hi_IN), so the phone can swap its bundled JSON for this answer.

The one intended difference (API.md §6): list order. The server has no file position for these rows, so it
sends a fixed order of its own; the lists are compared sorted."""

from typing import Any

import pytest

from tests.conftest import Api
from tests.contract.test_catalogue_seed import read

pytestmark = pytest.mark.contract

LISTS = ("muscles", "muscle_groups", "exercises", "exercise_muscles", "equipment", "workout_categories")
# The mapping has no Hindi: the phone reads the English file in both languages.
NO_HINDI = {"exercise_muscles"}


def sorted_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda row: row.get("id") or (row["exercise_id"], row["muscle_id"]))


async def snapshot(api: Api, lang: str) -> dict[str, Any]:
    response = await api.client.get("/api/v1/catalog", params={"lang": lang})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


@pytest.mark.parametrize("lang", ["en", "hi"])
@pytest.mark.parametrize("name", LISTS)
async def test_each_list_is_the_bundled_file(catalog_api: Api, lang: str, name: str) -> None:
    body = await snapshot(catalog_api, lang)
    bundled = read("en" if name in NO_HINDI else lang, f"{name}.json")

    assert sorted_rows(body[name]) == sorted_rows(bundled)


async def test_it_names_its_version_and_language(catalog_api: Api) -> None:
    meta = (await catalog_api.client.get("/api/v1/meta/catalog")).json()
    body = await snapshot(catalog_api, "hi")

    assert set(body) == {"catalog_version", "lang", *LISTS}
    assert (body["catalog_version"], body["lang"]) == (meta["catalog_version"], "hi")
