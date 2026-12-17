"""Stretching and cardio exercises are in the catalogue like the others, but only strength exercises count as
volume, records, recovery and the coach's training facts."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text

from app.repositories.privacy import progress_records
from app.repositories.progress import records
from app.seed.read import SeedData
from app.services.coach.context import person_context
from app.services.progress import refresh_records
from tests.conftest import Api
from tests.helpers import bearer, premium_plan, put_workout, sign_up

pytestmark = pytest.mark.integration

BENCH, STRETCH, CARDIO = (
    "flat_bench_press",
    "doorway_chest_stretch",
    "treadmill_run",
)  # two of them for the chest


async def get(api: Api, path: str, headers: dict[str, str] | None = None, **params: Any) -> Any:
    response = await api.client.get(f"/api/v1{path}", params=params, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def log_workout(api: Api, headers: dict[str, str], *exercises: str) -> None:
    """Yesterday, 3 done sets of each exercise: 50 kg and 10 reps (or seconds)."""
    done = {"kg": 50, "reps": 10, "done": True, "method": "manual"}
    body = {
        "id": "w1",
        "client_uuid": str(uuid.uuid4()),
        "name": "Mixed",
        "started_at": (datetime.now(UTC) - timedelta(hours=20)).isoformat(),
        "duration_s": 1800,
        "exercises": [
            {"exercise_id": key, "sets": [done | {"client_uuid": str(uuid.uuid4())} for _ in range(3)]}
            for key in exercises
        ],
    }
    response = await put_workout(api.client, headers, body)
    assert response.status_code == 201, response.text


async def person(api: Api, *exercises: str) -> tuple[uuid.UUID, dict[str, str]]:
    """Someone who logged one workout of these exercises, with their records rebuilt."""
    signed = await sign_up(api, f"{uuid.uuid4()}@example.com")
    user_id, headers = uuid.UUID(signed["user"]["id"]), bearer(signed["tokens"])
    await log_workout(api, headers, *exercises)
    async with api.db() as session:
        await refresh_records(session, user_id, api.app.state.progress_rules.valid_reps)
    return user_id, headers


# --- the catalogue ---


@pytest.mark.parametrize("exercise_type", ["stretching", "cardio"])
async def test_the_list_filters_by_the_new_types(
    catalog_api: Api, seed_data: SeedData, exercise_type: str
) -> None:
    page = await get(catalog_api, "/exercises", type=exercise_type, limit=100)

    expected = {e.id for e in seed_data.exercises if e.exercise_type == exercise_type}
    assert expected
    assert {item["id"] for item in page["items"]} == expected


@pytest.mark.parametrize(
    ("key", "types"),
    [(BENCH, {"compound", "isolation"}), (STRETCH, {"stretching"}), (CARDIO, {"cardio"})],
)
async def test_similar_exercises_are_of_the_same_kind(catalog_api: Api, key: str, types: set[str]) -> None:
    similar = (await get(catalog_api, f"/exercises/{key}"))["similar"]
    all_types = {row["id"]: row["exercise_type"] for row in (await get(catalog_api, "/catalog"))["exercises"]}

    assert similar
    assert {all_types[other] for other in similar} <= types


# --- what counts as strength training ---


async def test_only_strength_sets_are_volume_but_every_set_and_workout_counts(
    catalog_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.services.users.plan_of", premium_plan)
    _, headers = await person(catalog_api, BENCH, STRETCH, CARDIO)

    progress = await get(catalog_api, "/progress", headers, range="month", strength=True)

    [week] = [week for week in progress["weeks"] if week["workouts"]]
    assert (week["workouts"], week["sets"], week["volume_kg"], week["minutes"]) == (1, 9, 1500, 30)
    assert [series["exercise_id"] for series in progress["strength"]] == [BENCH]


async def test_stretching_and_cardio_set_no_records(catalog_api: Api) -> None:
    _, headers = await person(catalog_api, BENCH, STRETCH, CARDIO)

    shown = await get(catalog_api, "/progress/records", headers)

    assert {record["exercise_id"] for record in shown} == {BENCH}


async def test_records_leave_when_an_exercise_stops_being_strength(catalog_api: Api) -> None:
    """An admin can change the type. Saved records wait for the next workout, so reads skip them."""
    user_id, headers = await person(catalog_api, BENCH)
    change = text("UPDATE exercises SET exercise_type = :type WHERE key = :key")

    async with catalog_api.db() as session:  # rolled back: the catalogue outlives a test
        exported_before = await progress_records(session, user_id)
        await session.execute(change, {"type": "cardio", "key": BENCH})
        shown, exported = await records(session, user_id), await progress_records(session, user_id)
        await session.rollback()

    assert exported_before
    assert (list(shown), list(exported)) == ([], [])
    assert await get(catalog_api, "/progress/records", headers)


async def test_recovery_is_the_same_with_and_without_them(catalog_api: Api) -> None:
    _, mixed = await person(catalog_api, BENCH, STRETCH, CARDIO)
    _, strength_only = await person(catalog_api, BENCH)
    _, neither = await person(catalog_api, STRETCH, CARDIO)

    def estimate(recovery: dict[str, Any]) -> dict[str, tuple[str, float]]:
        return {m["muscle_id"]: (m["status"], m["load_72h"]) for m in recovery["muscles"]}

    expected = estimate(await get(catalog_api, "/recovery", strength_only))
    assert expected["pectoralis_major_sternal"] == ("recovering", 3)
    assert estimate(await get(catalog_api, "/recovery", mixed)) == expected
    assert set(estimate(await get(catalog_api, "/recovery", neither)).values()) == {("no_data", 0)}


async def test_the_coach_hears_only_of_strength_training_per_muscle_group(catalog_api: Api) -> None:
    mixed, _ = await person(catalog_api, BENCH, STRETCH, CARDIO)
    neither, _ = await person(catalog_api, STRETCH, CARDIO)

    async with catalog_api.db() as session:
        facts = [await person_context(session, user_id, datetime.now(UTC)) for user_id in (mixed, neither)]

    assert "Strength workouts per muscle group in the last 4 weeks: chest 1" in facts[0]
    assert "Strength workouts per muscle group in the last 4 weeks: none logged" in facts[1]
