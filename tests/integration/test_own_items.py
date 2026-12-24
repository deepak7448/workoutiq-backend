"""Own exercises and foods (API.md §7a, §10a): owner only, synced by the phone's id, usable wherever a
catalogue id is, and counted in everything the server adds up."""

import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import delete, func, select

from app.models.auth import User
from app.models.configuration import ConfigKey
from app.models.nutrition import UserFood
from app.models.workouts import UserExercise
from app.services.coach.context import person_context
from app.services.meta import MetaService
from app.services.progress import refresh_records
from app.services.recovery import RecoveryService
from app.services.retention import purge_expired
from tests.conftest import Api
from tests.helpers import (
    bearer,
    error_code,
    put_sets,
    put_workout,
    save_config,
    sign_up,
    signed_in,
    workout_body,
)
from tests.integration.test_nutrition_log import entry, log
from tests.integration.test_routines import put_routine

pytestmark = pytest.mark.integration

EXERCISES = "/api/v1/me/exercises"
FOODS = "/api/v1/me/foods"
OWN_EXERCISE_ID = "0b6f3c2e-6a51-4c8e-9d3f-1a2b3c4d5e60"
OWN_FOOD_ID = "0c7f3c2e-6a51-4c8e-9d3f-1a2b3c4d5e61"
OWN_EXERCISE = f"custom:{OWN_EXERCISE_ID}"
OWN_FOOD = f"custom:{OWN_FOOD_ID}"


def own_exercise(**changes: Any) -> dict[str, Any]:
    return {
        "name": "Landmine press",
        "equipment_id": "barbell",
        "exercise_type": "compound",
        "unit": "reps",
        "primary_muscle_id": "pectoralis_major_clavicular",
        "secondary_muscle_ids": ["deltoid_anterior", "triceps_lateral_head"],
    } | changes


def own_food(**changes: Any) -> dict[str, Any]:
    return {
        "name": "Mum's dal",
        "per_100g": {"kcal": 120, "protein_g": 7.5, "carbs_g": 15, "fat_g": 3.25},
        "serving": {"label": "1 bowl", "grams": 250},
    } | changes


async def put_own_exercise(api: Api, headers: dict[str, str], client_uuid: str, **changes: Any) -> Any:
    return await api.client.put(f"{EXERCISES}/{client_uuid}", json=own_exercise(**changes), headers=headers)


async def put_own_food(api: Api, headers: dict[str, str], client_uuid: str, **changes: Any) -> Any:
    return await api.client.put(f"{FOODS}/{client_uuid}", json=own_food(**changes), headers=headers)


def own_workout() -> dict[str, Any]:
    """The manual fixture with its bench block on the own exercise."""
    body = workout_body("manual")
    body["exercises"][0]["exercise_id"] = OWN_EXERCISE
    return body


async def user_id_of(api: Api, headers: dict[str, str]) -> uuid.UUID:
    return uuid.UUID((await api.client.get("/api/v1/me", headers=headers)).json()["id"])


# --- own exercises ---


async def test_own_exercise_create_replace_list_and_delete(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)

    created = await put_own_exercise(catalog_api, headers, OWN_EXERCISE_ID)
    replaced = await put_own_exercise(catalog_api, headers, OWN_EXERCISE_ID, unit="time", name="  Hold  ")
    listed = (await catalog_api.client.get(EXERCISES, headers=headers)).json()
    deleted = await catalog_api.client.delete(f"{EXERCISES}/{OWN_EXERCISE_ID}", headers=headers)
    deleted_again = await catalog_api.client.delete(f"{EXERCISES}/{OWN_EXERCISE_ID}", headers=headers)
    after = (await catalog_api.client.get(EXERCISES, headers=headers)).json()

    assert created.status_code == 201
    assert created.json() == {
        "id": OWN_EXERCISE,
        "client_uuid": OWN_EXERCISE_ID,
        **own_exercise(),
        "own": True,
        "deleted": False,
        "updated_at": created.json()["updated_at"],
    }
    assert replaced.status_code == 200
    assert (replaced.json()["unit"], replaced.json()["name"]) == ("time", "Hold")
    assert [row["id"] for row in listed] == [OWN_EXERCISE]
    assert (deleted.status_code, deleted_again.status_code) == (204, 204)
    assert after == []  # nothing named it, so it is erased


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"equipment_id": "spaceship"}, "equipment_id"),
        ({"primary_muscle_id": "wings"}, "primary_muscle_id"),
        ({"secondary_muscle_ids": ["wings"]}, "secondary_muscle_ids[0]"),
        ({"secondary_muscle_ids": ["pectoralis_major_clavicular"]}, "secondary_muscle_ids"),
        ({"exercise_type": "yoga"}, "exercise_type"),
        ({"name": "   "}, "name"),
    ],
)
async def test_own_exercise_bad_fields_are_422(catalog_api: Api, changes: dict[str, Any], field: str) -> None:
    headers = await signed_in(catalog_api)

    response = await put_own_exercise(catalog_api, headers, OWN_EXERCISE_ID, **changes)

    assert (response.status_code, error_code(response)) == (422, "validation_failed")
    assert list(response.json()["error"]["fields"]) == [field]


async def test_own_items_are_owner_only(catalog_api: Api) -> None:
    asha = await signed_in(catalog_api, "asha@example.com")
    ravi = await signed_in(catalog_api, "ravi@example.com")
    await put_own_exercise(catalog_api, asha, OWN_EXERCISE_ID)
    await put_own_food(catalog_api, asha, OWN_FOOD_ID)

    ravis_exercises = (await catalog_api.client.get(EXERCISES, headers=ravi)).json()
    ravis_foods = (await catalog_api.client.get(FOODS, headers=ravi)).json()
    workout = await put_workout(catalog_api.client, ravi, own_workout())
    meal = await log(catalog_api, ravi, entry(food_id=OWN_FOOD))
    favourite = await catalog_api.client.put(f"/api/v1/me/favorites/{OWN_EXERCISE}", headers=ravi)
    ravis_delete = await catalog_api.client.delete(f"{EXERCISES}/{OWN_EXERCISE_ID}", headers=ravi)
    ravis_copy = await put_own_exercise(catalog_api, ravi, OWN_EXERCISE_ID, name="Ravi's")

    assert (ravis_exercises, ravis_foods) == ([], [])
    assert list(workout.json()["error"]["fields"]) == ["exercises[0].exercise_id"]
    assert list(meal.json()["error"]["fields"]) == ["food_id"]
    assert list(favourite.json()["error"]["fields"]) == ["exercise_id"]
    assert ravis_delete.status_code == 204
    assert ravis_copy.status_code == 201  # the same phone id is another row for another person
    ashas = (await catalog_api.client.get(EXERCISES, headers=asha)).json()
    assert [row["name"] for row in ashas] == ["Landmine press"]


async def test_the_cap_counts_kept_items_and_replacing_always_works(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    exercise_ids = [str(uuid.uuid4()) for _ in range(11)]
    for exercise_id in exercise_ids:  # under the default cap (100)
        await put_own_exercise(catalog_api, headers, exercise_id)
    for _ in range(10):
        await put_own_food(catalog_api, headers, str(uuid.uuid4()))
    # Lowered below what this person keeps: nothing is deleted, only new ones are refused.
    await save_config(catalog_api, ConfigKey.OWN_ITEMS, {"max_foods": 10, "max_exercises": 10})

    kept = await catalog_api.client.get(EXERCISES, headers=headers)
    replace = await put_own_exercise(catalog_api, headers, exercise_ids[0], name="Renamed")
    new = await put_own_exercise(catalog_api, headers, str(uuid.uuid4()))
    new_food = await put_own_food(catalog_api, headers, str(uuid.uuid4()))
    for exercise_id in exercise_ids[:2]:
        await catalog_api.client.delete(f"{EXERCISES}/{exercise_id}", headers=headers)
    after_delete = await put_own_exercise(catalog_api, headers, str(uuid.uuid4()))

    assert len(kept.json()) == 11
    assert replace.status_code == 200
    assert new.json()["error"]["fields"] == {"exercises": {"key": "errors.too_large", "params": {"max": 10}}}
    assert new_food.json()["error"]["fields"] == {"foods": {"key": "errors.too_large", "params": {"max": 10}}}
    assert after_delete.status_code == 201


async def test_a_bad_saved_cap_keeps_the_default(catalog_api: Api) -> None:
    await save_config(catalog_api, ConfigKey.OWN_ITEMS, {"max_foods": 0, "max_exercises": "lots"})
    headers = await signed_in(catalog_api)

    response = await put_own_exercise(catalog_api, headers, OWN_EXERCISE_ID)

    assert response.status_code == 201


async def test_a_used_exercise_is_hidden_on_delete_kept_in_its_workout_and_comes_back(
    catalog_api: Api,
) -> None:
    headers = await signed_in(catalog_api)
    await put_own_exercise(catalog_api, headers, OWN_EXERCISE_ID)
    body = own_workout()
    await put_workout(catalog_api.client, headers, body)
    await put_routine(
        catalog_api,
        headers,
        "r1",
        exercises=[{"exercise_id": OWN_EXERCISE, "sets": 3, "reps": "8", "rest_s": 60}],
    )
    await catalog_api.client.put(f"/api/v1/me/favorites/{OWN_EXERCISE}", headers=headers)
    favourites = (await catalog_api.client.get("/api/v1/me/favorites", headers=headers)).json()

    deleted = await catalog_api.client.delete(f"{EXERCISES}/{OWN_EXERCISE_ID}", headers=headers)
    listed = (await catalog_api.client.get(EXERCISES, headers=headers)).json()
    favourites_after = (await catalog_api.client.get("/api/v1/me/favorites", headers=headers)).json()
    refavourite = await catalog_api.client.put(f"/api/v1/me/favorites/{OWN_EXERCISE}", headers=headers)
    stored = (await catalog_api.client.get(f"/api/v1/workouts/{body['client_uuid']}", headers=headers)).json()
    resent = await put_workout(catalog_api.client, headers, body | {"notes": "edited offline"})
    revived = await put_own_exercise(catalog_api, headers, OWN_EXERCISE_ID)

    assert favourites == [OWN_EXERCISE]
    assert deleted.status_code == 204
    assert [(row["id"], row["deleted"]) for row in listed] == [(OWN_EXERCISE, True)]
    assert OWN_EXERCISE not in favourites_after
    assert refavourite.status_code == 422
    assert stored["exercises"][0]["exercise_id"] == OWN_EXERCISE
    assert resent.status_code == 200  # an offline edit of an old workout still syncs
    assert (revived.status_code, revived.json()["deleted"]) == (200, False)


async def test_a_routine_names_own_exercises_by_their_ref(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    await put_own_exercise(catalog_api, headers, OWN_EXERCISE_ID)

    saved = await put_routine(
        catalog_api,
        headers,
        "r1",
        exercises=[{"exercise_id": OWN_EXERCISE, "sets": 3, "reps": "8", "rest_s": 60}],
    )
    unknown = await put_routine(
        catalog_api,
        headers,
        "r2",
        exercises=[{"exercise_id": f"custom:{uuid.uuid4()}", "sets": 3, "reps": "8", "rest_s": 60}],
    )

    assert saved.status_code == 201
    assert saved.json()["exercises"][0]["exercise_id"] == OWN_EXERCISE
    assert list(unknown.json()["error"]["fields"]) == ["exercises[0].exercise_id"]


# --- own exercises in what the server adds up ---


async def test_own_exercises_are_counted(catalog_api: Api) -> None:
    signed = await sign_up(catalog_api, "asha@example.com")
    headers = bearer(signed["tokens"])
    user_id = uuid.UUID(signed["user"]["id"])
    await put_own_exercise(catalog_api, headers, OWN_EXERCISE_ID)
    body = own_workout()
    assert (await put_workout(catalog_api.client, headers, body)).status_code == 201
    assert (await put_sets(catalog_api.client, headers, body)).status_code == 200
    started = datetime.fromisoformat(body["started_at"])
    as_of = started + timedelta(seconds=body["duration_s"] + 60)

    async with catalog_api.db() as session:
        await refresh_records(session, user_id, catalog_api.app.state.progress_rules.valid_reps)
        await session.commit()
        recovery = await RecoveryService(session, catalog_api.app.state.progress_rules).recovery(
            user_id, as_of
        )
        context = await person_context(session, user_id, as_of)
    history = (await catalog_api.client.get("/api/v1/workouts", headers=headers)).json()["items"]
    records = (await catalog_api.client.get("/api/v1/progress/records", headers=headers)).json()

    assert history[0]["set_count"] == 5  # 3 bench + 2 rows
    heaviest = {(r["exercise_id"], r["record_type"]): r for r in records}[OWN_EXERCISE, "heaviest_set"]
    assert heaviest["kg"] == 62.5
    loads = {m.muscle_id: m.load_72h for m in recovery.muscles}
    assert loads["pectoralis_major_clavicular"] == 3.0  # 3 sets x primary 1
    assert loads["triceps_lateral_head"] == 1.5  # x secondary 0.5
    assert "chest 1" in context


# --- own foods ---


async def test_own_food_create_replace_list_and_delete(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)

    created = await put_own_food(catalog_api, headers, OWN_FOOD_ID)
    replaced = await put_own_food(catalog_api, headers, OWN_FOOD_ID, serving=None)
    listed = (await catalog_api.client.get(FOODS, headers=headers)).json()
    deleted = await catalog_api.client.delete(f"{FOODS}/{OWN_FOOD_ID}", headers=headers)
    after = (await catalog_api.client.get(FOODS, headers=headers)).json()

    assert created.status_code == 201
    assert created.json() == {
        "id": OWN_FOOD,
        "client_uuid": OWN_FOOD_ID,
        **own_food(),
        "own": True,
        "deleted": False,
        "updated_at": created.json()["updated_at"],
    }
    assert (replaced.status_code, replaced.json()["serving"]) == (200, None)
    assert [row["id"] for row in listed] == [OWN_FOOD]
    assert deleted.status_code == 204
    assert after == []


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"per_100g": {"kcal": 901, "protein_g": 1, "carbs_g": 1, "fat_g": 1}}, "per_100g.kcal"),
        ({"per_100g": {"kcal": 100, "protein_g": 101, "carbs_g": 1, "fat_g": 1}}, "per_100g.protein_g"),
        ({"serving": {"label": "bowl", "grams": 0}}, "serving.grams"),
        ({"name": ""}, "name"),
    ],
)
async def test_own_food_bad_fields_are_422(catalog_api: Api, changes: dict[str, Any], field: str) -> None:
    headers = await signed_in(catalog_api)

    response = await put_own_food(catalog_api, headers, OWN_FOOD_ID, **changes)

    assert (response.status_code, error_code(response)) == (422, "validation_failed")
    assert list(response.json()["error"]["fields"]) == [field]


async def test_logging_an_own_food_by_grams_and_by_serving(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    await put_own_food(catalog_api, headers, OWN_FOOD_ID)

    by_grams = await log(
        catalog_api, headers, entry(client_id="a", food_id=OWN_FOOD, portion_id="g", quantity=200)
    )
    by_serving = await log(
        catalog_api, headers, entry(client_id="b", food_id=OWN_FOOD, portion_id="serving", quantity=1.5)
    )
    wrong_portion = await log(
        catalog_api, headers, entry(client_id="c", food_id=OWN_FOOD, portion_id="katori")
    )
    await put_own_food(catalog_api, headers, OWN_FOOD_ID, serving=None)
    no_serving = await log(catalog_api, headers, entry(client_id="d", food_id=OWN_FOOD, portion_id="serving"))
    kept = (await catalog_api.client.get("/api/v1/nutrition/meals", headers=headers)).json()["items"]

    assert by_grams.status_code == 201
    assert {k: by_grams.json()[k] for k in ("food_id", "portion_id", "grams", "kcal", "protein_g")} == {
        "food_id": OWN_FOOD,
        "portion_id": "g",
        "grams": 200.0,
        "kcal": 240.0,
        "protein_g": 15.0,
    }
    assert (by_serving.json()["portion_id"], by_serving.json()["grams"]) == ("serving", 375.0)
    assert list(wrong_portion.json()["error"]["fields"]) == ["portion_id"]
    assert list(no_serving.json()["error"]["fields"]) == ["portion_id"]
    assert {row["grams"] for row in kept} == {200.0, 375.0}  # the edit didn't rewrite logged amounts


async def test_a_logged_food_is_hidden_on_delete_and_the_purge_erases_it_once_unused(
    catalog_api: Api,
) -> None:
    headers = await signed_in(catalog_api)
    await put_own_food(catalog_api, headers, OWN_FOOD_ID)
    await log(catalog_api, headers, entry(client_id="a", food_id=OWN_FOOD))

    await catalog_api.client.delete(f"{FOODS}/{OWN_FOOD_ID}", headers=headers)
    hidden = (await catalog_api.client.get(FOODS, headers=headers)).json()
    offline_entry = await log(catalog_api, headers, entry(client_id="b", food_id=OWN_FOOD))
    kept = await purge(catalog_api)
    await catalog_api.client.delete("/api/v1/nutrition/meals/a", headers=headers)
    await catalog_api.client.delete("/api/v1/nutrition/meals/b", headers=headers)
    erased = await purge(catalog_api)

    assert [(row["id"], row["deleted"]) for row in hidden] == [(OWN_FOOD, True)]
    assert offline_entry.status_code == 201  # logged on the phone before the delete reached it
    assert kept["unused_own_foods"] == 0
    assert erased["unused_own_foods"] == 1
    assert (await catalog_api.client.get(FOODS, headers=headers)).json() == []


async def test_the_purge_erases_an_unused_deleted_exercise(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    await put_own_exercise(catalog_api, headers, OWN_EXERCISE_ID)
    body = own_workout()
    await put_workout(catalog_api.client, headers, body)
    await catalog_api.client.delete(f"{EXERCISES}/{OWN_EXERCISE_ID}", headers=headers)

    kept = await purge(catalog_api)
    await catalog_api.client.delete(
        f"/api/v1/workouts/{body['client_uuid']}", headers=headers | {"Idempotency-Key": str(uuid.uuid4())}
    )
    erased = await purge(catalog_api)

    assert (kept["unused_own_exercises"], erased["unused_own_exercises"]) == (0, 1)


async def purge(api: Api) -> dict[str, int]:
    async with api.db() as session:
        meta = MetaService(session, api.app.state.configuration)
        return await purge_expired(session, api.storage, api.app.state.redis, meta)


async def test_deleting_the_account_removes_own_items_in_use(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    await put_own_exercise(catalog_api, headers, OWN_EXERCISE_ID)
    await put_own_food(catalog_api, headers, OWN_FOOD_ID)
    await put_workout(catalog_api.client, headers, own_workout())
    await log(catalog_api, headers, entry(food_id=OWN_FOOD))
    user_id = await user_id_of(catalog_api, headers)

    async with catalog_api.db() as session:
        await session.execute(delete(User).where(User.id == user_id))  # what purge_account does
        await session.commit()
        exercises = await session.scalar(select(func.count()).select_from(UserExercise))
        foods = await session.scalar(select(func.count()).select_from(UserFood))

    assert (exercises, foods) == (0, 0)
