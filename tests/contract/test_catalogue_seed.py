"""The catalogue API serves the seed field for field, under the same readable ids, checked against
fitzone-design/data (read in place), so a pass means the phone can switch from its bundled JSON to the API and
show the same text."""

import json
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import Api
from tests.helpers import bearer, premium_plan, sign_up

pytestmark = pytest.mark.contract

ROOT = Path(__file__).resolve().parents[3]
DATA = ROOT / "fitzone-design" / "data"
ALL = {"limit": "500"}
# API.md §20: media slots are objects with a status and the thumbnail is a URL, so these differ on purpose.
REPLACED_BY_DESIGN = {"media", "thumbnail"}


def read(name: str) -> Any:
    return json.loads((DATA / name).read_text())


def by_id(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {row["id"]: row for row in rows}


def assert_same(api_row: dict[str, Any], seed_row: dict[str, Any], skip: set[str] | None = None) -> None:
    """The fields both rows have hold the same values."""
    keys = (set(api_row) & set(seed_row)) - (skip or set())
    assert {k: api_row[k] for k in keys} == {k: seed_row[k] for k in keys}, seed_row.get("id")


async def get(api: Api, path: str, **params: str) -> Any:
    response = await api.client.get(path, params=params)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize(
    ("path", "file"),
    [
        ("/api/v1/muscle-groups", "muscle_groups.json"),
        ("/api/v1/equipment", "equipment.json"),
        ("/api/v1/workout-categories", "workout_categories.json"),
    ],
)
async def test_small_lists_are_the_seed(catalog_api: Api, path: str, file: str) -> None:
    assert by_id(await get(catalog_api, path)) == by_id(read(file))


async def test_muscles_are_the_seed(catalog_api: Api) -> None:
    served = by_id((await get(catalog_api, "/api/v1/muscles", **ALL))["items"])
    seed = by_id(read("muscles.json"))

    assert served.keys() == seed.keys()
    for muscle_id, row in seed.items():
        assert served[muscle_id].keys() == row.keys()
        assert_same(served[muscle_id], row)


async def test_exercises_are_the_seed(catalog_api: Api) -> None:
    mapping = read("exercise_muscles.json")
    for row in read("exercises.json"):
        body = await get(catalog_api, f"/api/v1/exercises/{row['id']}")

        assert_same(body, row, skip=REPLACED_BY_DESIGN)
        roles = sorted((m["muscle_id"], m["role"]) for m in mapping if m["exercise_id"] == row["id"])
        assert sorted((m["id"], m["role"]) for m in body["muscles"]) == roles, row["id"]


async def test_exercise_detail_keeps_every_seed_field(catalog_api: Api) -> None:
    row = read("exercises.json")[0]
    body = await get(catalog_api, f"/api/v1/exercises/{row['id']}")

    assert set(row) - set(body) - REPLACED_BY_DESIGN == set()


async def test_seed_list_order_is_kept(catalog_api: Api) -> None:
    muscle = await get(catalog_api, "/api/v1/muscles/pectoralis_major_clavicular")
    exercise = await get(catalog_api, "/api/v1/exercises/dumbbell_bench_press")

    assert muscle["related"] == ["pectoralis_major_sternal", "deltoid_anterior", "pectoralis_minor"]
    assert exercise["equipment_ids"] == ["dumbbells", "bench"]


async def test_programs_are_the_seed(catalog_api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.users.plan_of", premium_plan)
    premium = bearer((await sign_up(catalog_api, "asha@example.com"))["tokens"])
    seed = by_id(read("programs.json")["programs"])

    cards = await get(catalog_api, "/api/v1/programs", **ALL)
    assert set(by_id(cards["items"])) == set(seed)
    for program_id, row in seed.items():
        response = await catalog_api.client.get(f"/api/v1/programs/{program_id}", headers=premium)
        assert response.json() == row


async def test_foods_are_the_seed(catalog_api: Api) -> None:
    served = by_id((await get(catalog_api, "/api/v1/nutrition/foods", **ALL))["items"])

    for row in read("foods.json")["foods"]:
        body = served[row["id"]]
        assert_same(body, row, skip={"portions"})
        assert [p["id"] for p in body["portions"]] == [p["id"] for p in row["portions"]], row["id"]
        for portion, seed_portion in zip(body["portions"], row["portions"], strict=True):
            assert_same(portion, seed_portion)


async def test_foods_keep_every_seed_field(catalog_api: Api) -> None:
    row = read("foods.json")["foods"][0]
    body = await get(catalog_api, f"/api/v1/nutrition/foods/{row['id']}")

    # English only (user, 2026-12-23): the server no longer serves `hindi_name`, which content-curator is
    # removing from foods.json (pending.md).
    assert set(row) - set(body) - {"hindi_name"} == set()
    assert set(row["portions"][0]) - set(body["portions"][0]) == set()


async def test_meal_plans_are_the_seed(catalog_api: Api) -> None:
    served = by_id(await get(catalog_api, "/api/v1/nutrition/meal-plans"))
    seed = by_id(read("foods.json")["meal_plans"]["plans"])

    assert set(served) == set(seed)
    for plan_id, row in seed.items():
        body = served[plan_id]
        assert_same(body, row, skip={"meals"})
        # The API lists all four meals; the seed leaves out empty ones.
        assert {meal: items for meal, items in body["meals"].items() if items} == row["meals"], plan_id
