"""Workout sync (API.md §4, BUILD_PLAN phase 3): idempotency, reconcile, ownership, bounds, status mapping,
history reads and the automatic-count deletion."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
import time_machine
from sqlalchemy import event, func, select

from app.models.catalogue import Exercise
from app.models.configuration import ConfigKey
from app.models.workouts import ProgressRecord, UserWorkout, WorkoutSet
from app.services import rate_limit
from app.worker.jobs.progress import ProgressRebuildFailed, refresh_progress_records
from tests.conftest import Api
from tests.helpers import (
    bookmark,
    error_code,
    flat_sets,
    import_body,
    put_heart_rate,
    put_import,
    put_sets,
    put_workout,
    read_back,
    save_config,
    save_heart_rate_to_account,
    signed_in,
    values,
    workout_body,
)

pytestmark = pytest.mark.integration


async def count(api: Api, model: Any) -> int:
    async with api.db() as session:
        return await session.scalar(select(func.count()).select_from(model)) or 0


def uid() -> str:
    return str(uuid.uuid4())


async def my_id(api: Api, headers: dict[str, str]) -> str:
    user_id: str = (await api.client.get("/api/v1/me", headers=headers)).json()["id"]
    return user_id


# --- idempotency ---


async def test_the_same_upload_three_times_makes_one_workout(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body()

    responses = [await put_workout(catalog_api.client, headers, body) for _ in range(3)]

    assert [response.status_code for response in responses] == [201, 200, 200]
    assert len({response.json()["id"] for response in responses}) == 1
    assert await count(catalog_api, UserWorkout) == 1
    assert await count(catalog_api, WorkoutSet) == 5


async def test_a_repeat_after_the_replay_cache_is_gone_still_makes_no_copy(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body()
    first = await put_workout(catalog_api.client, headers, body)
    await catalog_api.app.state.redis.flushdb()

    again = await put_workout(catalog_api.client, headers, body)

    assert again.status_code == 200
    assert again.json()["id"] == first.json()["id"]
    assert await count(catalog_api, UserWorkout) == 1


async def test_two_uploads_at_once_make_one_workout(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body()

    responses = await asyncio.gather(*(put_workout(catalog_api.client, headers, body) for _ in range(2)))

    assert sorted(response.status_code for response in responses) == [200, 201]
    assert await count(catalog_api, UserWorkout) == 1
    assert await count(catalog_api, WorkoutSet) == 5


async def test_an_edit_with_the_same_client_uuid_replaces_the_workout(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body()
    first = await put_workout(catalog_api.client, headers, body)
    edited = workout_body(name="Upper A (edited)", notes="Grip felt off.")
    edited["exercises"][0]["sets"][0]["kg"] = 65
    edited["exercises"][0]["sets"].pop()  # a set removed
    edited["exercises"].pop(1)  # an exercise removed

    response = await put_workout(catalog_api.client, headers, edited)

    assert response.status_code == 200
    assert response.json()["id"] == first.json()["id"]
    stored = (await catalog_api.client.get(f"/api/v1/workouts/{body['client_uuid']}", headers=headers)).json()
    assert stored["name"] == "Upper A (edited)"
    assert stored["notes"] == "Grip felt off."
    assert [x["exercise_id"] for x in stored["exercises"]] == ["flat_bench_press"]
    assert [done["kg"] for done in stored["exercises"][0]["sets"]] == [65, 62.5]
    assert await count(catalog_api, WorkoutSet) == 2


async def test_sets_keep_their_ids_across_edits(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body()
    await put_workout(catalog_api.client, headers, body)
    before = (await put_sets(catalog_api.client, headers, body)).json()["sets"]
    body["exercises"][0]["sets"][0]["reps"] = 9

    after = (await put_sets(catalog_api.client, headers, body)).json()["sets"]

    assert before == after


async def test_upload_sets_removes_a_set_that_disappeared(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body()
    await put_workout(catalog_api.client, headers, body)
    sets = flat_sets(body)[:-1]

    response = await catalog_api.client.put(
        f"/api/v1/workouts/{body['client_uuid']}/sets", json=sets, headers=headers
    )

    assert response.status_code == 200
    assert [row["client_uuid"] for row in response.json()["sets"]] == [done["client_uuid"] for done in sets]
    assert await count(catalog_api, WorkoutSet) == 4


async def test_upload_sets_adds_a_new_exercise_at_the_end(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body()
    await put_workout(catalog_api.client, headers, body)
    sets = [*flat_sets(body), {**flat_sets(body)[0], "client_uuid": uid(), "exercise_id": "deadlift"}]

    await catalog_api.client.put(f"/api/v1/workouts/{body['client_uuid']}/sets", json=sets, headers=headers)

    stored = (await catalog_api.client.get(f"/api/v1/workouts/{body['client_uuid']}", headers=headers)).json()
    assert [x["exercise_id"] for x in stored["exercises"]] == ["flat_bench_press", "dumbbell_row", "deadlift"]


async def test_skipped_sets_without_client_uuid_are_kept_once(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body("skipped_set")

    for _ in range(2):
        await put_workout(catalog_api.client, headers, body)
        await catalog_api.app.state.redis.flushdb()  # no replay: the sets are really rewritten
        response = await put_sets(catalog_api.client, headers, body)
        assert response.status_code == 200

    stored = (await catalog_api.client.get(f"/api/v1/workouts/{body['client_uuid']}", headers=headers)).json()
    assert stored["exercises"] == read_back(body["exercises"])
    assert await count(catalog_api, WorkoutSet) == 3


async def test_upload_sets_before_the_workout_is_refused(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)

    response = await put_sets(catalog_api.client, headers, workout_body())

    assert response.status_code == 422
    assert error_code(response) == "workout_not_synced"


async def test_delete_twice_answers_204_both_times(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body()
    await put_workout(catalog_api.client, headers, body)
    path = f"/api/v1/workouts/{body['client_uuid']}"

    first = await catalog_api.client.delete(path, headers=headers | {"Idempotency-Key": uid()})
    second = await catalog_api.client.delete(path, headers=headers | {"Idempotency-Key": uid()})

    assert (first.status_code, second.status_code) == (204, 204)
    assert await count(catalog_api, UserWorkout) == 0
    assert await count(catalog_api, WorkoutSet) == 0


async def test_the_same_body_after_a_delete_is_stored_again_not_replayed(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body()
    await put_workout(catalog_api.client, headers, body)
    await catalog_api.client.delete(f"/api/v1/workouts/{body['client_uuid']}", headers=headers)

    again = await put_workout(catalog_api.client, headers, body)

    assert again.status_code == 201
    assert await count(catalog_api, UserWorkout) == 1


async def test_a_repeat_waits_for_the_first_then_gets_429(
    catalog_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body()
    monkeypatch.setattr("app.api.idempotency.WAIT_S", 0.2)
    lock = f"idem-lock:{await my_id(catalog_api, headers)}:{body['client_uuid']}"
    await catalog_api.app.state.redis.set(lock, "another-request", px=10_000)

    response = await put_workout(catalog_api.client, headers, body)

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "1"


# --- ownership ---


async def test_another_persons_workout_is_not_found_and_never_touched(catalog_api: Api) -> None:
    asha = await signed_in(catalog_api, "asha@example.com")
    ravi = await signed_in(catalog_api, "ravi@example.com")
    body = workout_body()
    await put_workout(catalog_api.client, asha, body)
    path = f"/api/v1/workouts/{body['client_uuid']}"

    read = await catalog_api.client.get(path, headers=ravi)
    sets = await put_sets(catalog_api.client, ravi, body)
    deleted = await catalog_api.client.delete(path, headers=ravi)
    listed = await catalog_api.client.get("/api/v1/workouts", headers=ravi)
    own = await put_workout(catalog_api.client, ravi, workout_body(name="Ravi's"))

    assert (read.status_code, error_code(read)) == (404, "not_found")
    assert (sets.status_code, error_code(sets)) == (422, "workout_not_synced")
    assert deleted.status_code == 204
    assert listed.json()["items"] == []
    assert own.status_code == 201  # Ravi's own row with the same client_uuid
    ashas = (await catalog_api.client.get(path, headers=asha)).json()
    assert ashas["name"] == "Upper A"
    assert await count(catalog_api, UserWorkout) == 2


# --- validation (API.md §4.3) ---


def with_set(**changes: Any) -> dict[str, Any]:
    body = workout_body()
    body["exercises"][0]["sets"][0] |= changes
    return body


SET_PATH = "exercises[0].sets[0]"
BOUNDS = [
    ("kg", 1000, 1000.01, "too_large"),
    ("kg", 0, -0.5, "too_small"),
    ("reps", 3600, 3601, "too_large"),
    ("reps", 0, -1, "too_small"),
    ("auto_reps", 3600, 3601, "too_large"),
    ("confidence", 1, 1.01, "too_large"),
    ("confidence", 0, -0.01, "too_small"),
]


@pytest.mark.parametrize(("field", "inside", "outside", "key"), BOUNDS)
async def test_set_bounds(catalog_api: Api, field: str, inside: float, outside: float, key: str) -> None:
    headers = await signed_in(catalog_api)

    ok = await put_workout(catalog_api.client, headers, with_set(**{field: inside}))
    refused = await put_workout(catalog_api.client, headers, with_set(**{field: outside}))

    assert ok.status_code in {200, 201}, ok.text
    assert refused.status_code == 422
    assert refused.json()["error"]["fields"][f"{SET_PATH}.{field}"]["key"] == f"errors.{key}"


@pytest.mark.parametrize(
    ("changes", "path"),
    [
        ({"duration_s": 0}, "duration_s"),
        ({"duration_s": 86_401}, "duration_s"),
        ({"name": ""}, "name"),
        ({"name": "x" * 81}, "name"),
        ({"notes": "x" * 2001}, "notes"),
        ({"started_at": "2026-12-08T18:30:00"}, "started_at"),  # no offset
        ({"started_at": "1999-12-31T23:59:59+00:00"}, "started_at"),
        ({"name": "Upper\u0000A"}, "name"),
    ],
)
async def test_workout_bounds(catalog_api: Api, changes: dict[str, Any], path: str) -> None:
    headers = await signed_in(catalog_api)

    response = await put_workout(catalog_api.client, headers, workout_body(**changes))

    assert response.status_code == 422
    assert path in response.json()["error"]["fields"]


def supersets(response: Any) -> list[int | None]:
    return [exercise["superset"] for exercise in response.json()["exercises"]]


async def test_a_superset_survives_upload_c2_and_read_back(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body()
    for exercise in body["exercises"]:
        exercise["superset"] = 3
    path = f"/api/v1/workouts/{body['client_uuid']}"

    uploaded = await put_workout(catalog_api.client, headers, body)
    sets = await put_sets(catalog_api.client, headers, body)  # C2 keeps the exercises as C1 sent them
    read = await catalog_api.client.get(path, headers=headers)

    assert (uploaded.status_code, sets.status_code) == (201, 200)
    assert supersets(uploaded) == supersets(read) == [3, 3]


async def test_an_upload_without_superset_reads_back_none(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body()
    body["exercises"][0]["superset"] = 1
    await put_workout(catalog_api.client, headers, body)
    del body["exercises"][0]["superset"]  # an older phone replaces it

    replaced = await put_workout(catalog_api.client, headers, body)
    read = await catalog_api.client.get(f"/api/v1/workouts/{body['client_uuid']}", headers=headers)

    assert supersets(replaced) == supersets(read) == [None, None]


@pytest.mark.parametrize("superset", [0, 51])
async def test_a_superset_out_of_range_is_refused(catalog_api: Api, superset: int) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body()
    body["exercises"][0]["superset"] = superset

    response = await put_workout(catalog_api.client, headers, body)

    assert response.status_code == 422
    assert "exercises[0].superset" in response.json()["error"]["fields"]


async def test_started_at_up_to_a_day_ahead_is_accepted(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    soon = (datetime.now(UTC) + timedelta(hours=23)).isoformat()
    late = (datetime.now(UTC) + timedelta(hours=25)).isoformat()

    ok = await put_workout(catalog_api.client, headers, workout_body(started_at=soon))
    refused = await put_workout(catalog_api.client, headers, workout_body(client_uuid=uid(), started_at=late))

    assert ok.status_code == 201
    assert "started_at" in refused.json()["error"]["fields"]


async def save_workout_limits(api: Api, **limits: int) -> None:
    await save_config(api, ConfigKey.LIMITS, {"workout": limits})


async def test_a_lowered_kg_limit_refuses_a_heavier_set_and_a_raised_one_accepts_it(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = with_set(kg=700)

    await save_workout_limits(catalog_api, max_kg=600)
    refused = await put_workout(catalog_api.client, headers, body)
    refused_sets = await put_sets(catalog_api.client, headers, body)
    await save_workout_limits(catalog_api, max_kg=800)
    accepted = await put_workout(catalog_api.client, headers, body)

    assert refused.status_code == 422
    assert refused.json()["error"]["fields"] == {
        f"{SET_PATH}.kg": {"key": "errors.too_large", "params": {"max": 600}}
    }
    assert refused_sets.status_code == 422  # no workout yet, but the sets are checked first
    assert accepted.status_code == 201, accepted.text


@pytest.mark.parametrize(
    ("limits", "changes", "path", "key"),
    [
        ({"max_reps": 600}, {"reps": 601}, f"{SET_PATH}.reps", "too_large"),
        ({"max_reps": 600}, {"auto_reps": 601}, f"{SET_PATH}.auto_reps", "too_large"),
        ({"max_duration_s": 3600}, {"duration_s": 3601}, "duration_s", "too_large"),
    ],
)
async def test_lowered_limits_give_the_schema_errors(
    catalog_api: Api, limits: dict[str, int], changes: dict[str, Any], path: str, key: str
) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body(**changes) if "duration_s" in changes else with_set(**changes)
    await save_workout_limits(catalog_api, **limits)

    response = await put_workout(catalog_api.client, headers, body)

    assert response.status_code == 422
    [limit] = limits.values()
    assert response.json()["error"]["fields"] == {path: {"key": f"errors.{key}", "params": {"max": limit}}}


async def test_lowered_size_limits_hold_for_both_uploads(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    keys = await exercise_keys(catalog_api, 11)
    template = workout_body()["exercises"][0]["sets"][0]

    def exercise(key: str, sets: int) -> dict[str, Any]:
        return {"exercise_id": key, "sets": [{**template, "client_uuid": uid()} for _ in range(sets)]}

    body = workout_body(exercises=[exercise(key, 10) for key in keys[:10]])
    await save_workout_limits(catalog_api, max_exercises=10, max_sets_per_exercise=10)

    biggest = await put_workout(catalog_api.client, headers, body)
    eleven_exercises = await put_workout(
        catalog_api.client, headers, body | {"exercises": [*body["exercises"], exercise(keys[10], 0)]}
    )
    eleven_sets = await put_workout(
        catalog_api.client, headers, body | {"exercises": [exercise(keys[0], 11)]}
    )
    an_11th_set_by_c2 = await catalog_api.client.put(
        f"/api/v1/workouts/{body['client_uuid']}/sets",
        headers=headers,
        json=[*flat_sets(body), {**template, "client_uuid": uid(), "exercise_id": keys[0]}],
    )

    assert biggest.status_code == 201, biggest.text
    over = {"key": "errors.field_invalid", "params": {"max": 10}}
    assert eleven_exercises.json()["error"]["fields"] == {"exercises": over}
    assert eleven_sets.json()["error"]["fields"] == {"exercises[0].sets": over}
    assert list(an_11th_set_by_c2.json()["error"]["fields"]) == ["[100]"]


async def test_a_lowered_daily_workout_cap_is_enforced(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    await save_config(catalog_api, ConfigKey.LIMITS, {"daily": {"workouts": 10}})
    user_id = await my_id(catalog_api, headers)
    for _ in range(9):
        await rate_limit.retry_after(catalog_api.app.state.redis, f"sync_day:{user_id}", 10, 24 * 3600)
    body = workout_body()

    tenth = await put_workout(catalog_api.client, headers, body)
    eleventh = await put_sets(catalog_api.client, headers, body)

    assert tenth.status_code == 201
    assert eleventh.status_code == 429


async def exercise_keys(api: Api, how_many: int) -> list[str]:
    async with api.db() as session:
        query = select(Exercise.key).where(Exercise.status == "published").order_by(Exercise.key)
        return list((await session.scalars(query.limit(how_many))).all())


def full_sets(template: dict[str, Any]) -> list[dict[str, Any]]:
    return [{**template, "client_uuid": uid()} for _ in range(100)]


async def test_size_limits(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body()
    template = body["exercises"][0]["sets"][0]
    keys = await exercise_keys(catalog_api, 61)
    body["exercises"] = [{"exercise_id": key, "sets": full_sets(template)} for key in keys[:60]]

    biggest = await put_workout(catalog_api.client, headers, body)
    sets = await put_sets(catalog_api.client, headers, body)
    too_many = await put_workout(
        catalog_api.client, headers, body | {"exercises": [*body["exercises"], body["exercises"][0]]}
    )

    assert biggest.status_code == 201, biggest.text
    assert sets.status_code == 200
    assert await count(catalog_api, WorkoutSet) == 6000
    assert "exercises" in too_many.json()["error"]["fields"]


async def test_upload_sets_keeps_the_per_workout_bounds(catalog_api: Api) -> None:
    """C2 can't grow a workout past what C1 accepts: 60 exercises, 100 sets each."""
    headers = await signed_in(catalog_api)
    body = workout_body()
    template = body["exercises"][0]["sets"][0]
    keys = await exercise_keys(catalog_api, 61)
    body["exercises"] = [{"exercise_id": key, "sets": full_sets(template)} for key in keys[:60]]
    await put_workout(catalog_api.client, headers, body)
    path = f"/api/v1/workouts/{body['client_uuid']}/sets"
    # One set of the second exercise moves, so the list stays at C2's 6,000-set cap.
    sets = flat_sets(body)
    del sets[100]

    a_61st_exercise = await catalog_api.client.put(
        path, headers=headers, json=[*sets, {**template, "client_uuid": uid(), "exercise_id": keys[60]}]
    )
    a_101st_set = await catalog_api.client.put(
        path, headers=headers, json=[*sets, {**template, "client_uuid": uid(), "exercise_id": keys[0]}]
    )

    assert a_61st_exercise.json()["error"]["fields"] == {
        "[5999].exercise_id": {"key": "errors.field_invalid", "params": {}}
    }
    assert list(a_101st_set.json()["error"]["fields"]) == ["[5999]"]
    assert await count(catalog_api, WorkoutSet) == 6000


async def test_a_body_over_5_mb_is_413(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body(notes="x" * 5_000_001)

    response = await put_workout(catalog_api.client, headers, body)

    assert response.status_code == 413
    assert error_code(response) == "payload_too_large"


@pytest.mark.parametrize(
    ("body", "path"),
    [
        (with_set(done=False), f"{SET_PATH}.reps"),  # a skipped set with reps
        (with_set(reps=None), f"{SET_PATH}.reps"),  # a logged set without
        (with_set(client_uuid=None), f"{SET_PATH}.client_uuid"),  # a logged set without its id
        (with_set(method="laser"), f"{SET_PATH}.method"),
    ],
)
async def test_set_rules(catalog_api: Api, body: dict[str, Any], path: str) -> None:
    headers = await signed_in(catalog_api)

    response = await put_workout(catalog_api.client, headers, body)

    assert response.status_code == 422
    assert path in response.json()["error"]["fields"]


async def test_unknown_or_draft_exercise_is_refused(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body()
    body["exercises"][1]["exercise_id"] = "moon_press"

    response = await put_workout(catalog_api.client, headers, body)

    assert response.status_code == 422
    assert response.json()["error"]["fields"] == {
        "exercises[1].exercise_id": {"key": "errors.field_invalid", "params": {}}
    }
    assert await count(catalog_api, UserWorkout) == 0


async def test_a_set_id_twice_is_refused(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body()
    body["exercises"][1]["sets"][0]["client_uuid"] = body["exercises"][0]["sets"][0]["client_uuid"]

    response = await put_workout(catalog_api.client, headers, body)

    assert response.status_code == 422
    assert "exercises[1].sets[0].client_uuid" in response.json()["error"]["fields"]


async def test_path_and_body_client_uuid_must_match(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body()

    response = await catalog_api.client.put(f"/api/v1/workouts/{uid()}", json=body, headers=headers)

    assert response.status_code == 422
    assert error_code(response) == "client_uuid_mismatch"


async def test_unknown_fields_are_ignored(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body(merged_import_id=None, sample_data=False, future_field={"x": 1})

    assert (await put_workout(catalog_api.client, headers, body)).status_code == 201


async def test_an_old_build_sending_warmup_counts_the_set_like_any_other(catalog_api: Api) -> None:
    # Warm-up sets were removed (user, 2026-12-24); a test build from before still sends the flag.
    headers = await signed_in(catalog_api)
    body = workout_body()
    body["exercises"][0]["sets"][0]["warmup"] = True

    response = await put_workout(catalog_api.client, headers, body)
    history = (await catalog_api.client.get("/api/v1/workouts", headers=headers)).json()["items"]

    assert response.status_code == 201
    assert "warmup" not in response.json()["exercises"][0]["sets"][0]
    assert history[0]["set_count"] == sum(done["done"] for x in body["exercises"] for done in x["sets"])


# --- status mapping (API.md §4.6) ---


async def test_signed_out_and_expired_tokens_are_401(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body()

    no_token = await catalog_api.client.put(f"/api/v1/workouts/{body['client_uuid']}", json=body)
    with time_machine.travel(datetime.now(UTC) + timedelta(minutes=16)):
        expired = await put_workout(catalog_api.client, headers, body)

    assert no_token.status_code == 401
    assert (expired.status_code, error_code(expired)) == (401, "token_expired")


async def test_sync_writes_are_rate_limited(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    user_id = await my_id(catalog_api, headers)
    # A full window (120 / min) without sending 120 workouts.
    for _ in range(120):
        await rate_limit.retry_after(catalog_api.app.state.redis, f"sync:{user_id}", 120, 60)

    response = await put_workout(catalog_api.client, headers, workout_body())

    assert response.status_code == 429
    assert error_code(response) == "rate_limited"
    assert "Retry-After" in response.headers


async def test_whole_workouts_have_their_own_read_limit(catalog_api: Api) -> None:
    """60 a minute for pages of whole workouts and single ones together; plain History goes on."""
    headers = await signed_in(catalog_api)
    body = workout_body()
    await put_workout(catalog_api.client, headers, body)
    one, page = f"/api/v1/workouts/{body['client_uuid']}", "/api/v1/workouts?include=sets"
    user_id = await my_id(catalog_api, headers)
    for _ in range(58):
        await rate_limit.retry_after(catalog_api.app.state.redis, f"full_workouts:{user_id}", 60, 60)

    statuses = [
        (await catalog_api.client.get(url, headers=headers)).status_code
        for url in (one, page, one, page, "/api/v1/workouts")
    ]

    assert statuses == [200, 200, 429, 429, 200]


async def test_a_database_outage_is_503_with_retry_after(
    catalog_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = await signed_in(catalog_api)

    async def refused(*args: Any, **kwargs: Any) -> Any:
        raise ConnectionRefusedError("database down")

    monkeypatch.setattr("app.repositories.workouts.upsert_workout", refused)
    response = await put_workout(catalog_api.client, headers, workout_body())

    assert response.status_code == 503
    assert error_code(response) == "unavailable"
    assert response.headers["Retry-After"] == "5"


async def test_a_full_sync_logs_no_workout_values(
    catalog_api: Api, capsys: pytest.CaptureFixture[str]
) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body("camera_corrected", notes="Private note about my knee")
    await put_workout(catalog_api.client, headers, body)
    await put_sets(catalog_api.client, headers, body)
    await catalog_api.client.get(f"/api/v1/workouts/{body['client_uuid']}", headers=headers)
    await put_workout(catalog_api.client, headers, with_set(kg=1001))  # a refused one too

    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    logged = set(values(lines))
    logged_keys = {key for line in lines for key in line}

    # Parsed values, not substrings: a timestamp or duration can contain "12.5" by chance.
    assert any(line.get("route") == "/api/v1/workouts/{client_uuid}" for line in lines)
    assert not any("knee" in str(value) for value in logged)
    assert not {"kg", "reps", "auto_reps", "confidence", "notes", "heart_rate"} & logged_keys
    assert not {12.5, 0.91, 1001, "12.5", "0.91", "1001"} & logged


# --- reads ---


async def test_get_returns_what_the_phone_sent(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body("camera_corrected")
    created = (await put_workout(catalog_api.client, headers, body)).json()

    stored = (await catalog_api.client.get(f"/api/v1/workouts/{body['client_uuid']}", headers=headers)).json()

    assert stored == created
    assert stored["started_at"] == "2026-11-09T07:05:00+05:30"
    assert stored["local_id"] == body["id"]
    assert stored["routine_id"] == body["routine_id"]
    assert stored["exercises"] == read_back(body["exercises"])
    assert stored["heart_rate"] is None


async def test_history_is_newest_first_and_keyset_paged(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    start = datetime(2026, 11, 1, 18, 0, tzinfo=UTC)
    for day in range(5):
        body = workout_body(client_uuid=uid(), started_at=(start + timedelta(days=day)).isoformat())
        body["exercises"][0]["sets"][2] |= {"done": False, "reps": None, "client_uuid": None}
        await put_workout(catalog_api.client, headers, body)

    first = (await catalog_api.client.get("/api/v1/workouts?limit=2", headers=headers)).json()
    cursor = first["next_cursor"]
    second = (
        await catalog_api.client.get(f"/api/v1/workouts?limit=2&cursor={cursor}", headers=headers)
    ).json()
    third = (
        await catalog_api.client.get(
            f"/api/v1/workouts?limit=2&cursor={second['next_cursor']}", headers=headers
        )
    ).json()
    days = [item["started_at"][:10] for item in first["items"] + second["items"] + third["items"]]

    assert days == ["2026-11-05", "2026-11-04", "2026-11-03", "2026-11-02", "2026-11-01"]
    assert third["next_cursor"] is None
    item = first["items"][0]
    assert (item["source"], item["exercise_count"], item["set_count"]) == ("app", 2, 4)
    window = await catalog_api.client.get(
        "/api/v1/workouts",
        params={"from": "2026-11-02T00:00:00+00:00", "to": "2026-11-04T00:00:00+00:00"},
        headers=headers,
    )
    assert [item["started_at"][:10] for item in window.json()["items"]] == ["2026-11-03", "2026-11-02"]


async def all_pages(api: Api, headers: dict[str, str], limit: int, **params: str) -> list[dict[str, Any]]:
    """Every workout of the list, read `limit` at a time."""
    items: list[dict[str, Any]] = []
    query: dict[str, Any] = {"limit": limit, **params}
    while True:
        response = await api.client.get("/api/v1/workouts", params=query, headers=headers)
        assert response.status_code == 200, response.text
        page = response.json()
        assert len(page["items"]) <= limit
        items += page["items"]
        if page["next_cursor"] is None:
            return items
        query["cursor"] = page["next_cursor"]


async def test_include_sets_pages_whole_workouts_in_history_order(catalog_api: Api) -> None:
    """Three of the five start at the same moment, so pages split between equal times."""
    headers = await signed_in(catalog_api)
    await save_heart_rate_to_account(catalog_api.client, headers)
    for day in (1, 2, 2, 2, 3):
        body = workout_body(client_uuid=uid(), started_at=f"2026-11-0{day}T18:00:00+05:30")
        body["exercises"].append({"exercise_id": "preacher_curl", "sets": []})
        await put_workout(catalog_api.client, headers, body)
        if day == 3:
            await put_heart_rate(catalog_api.client, headers, "workout", body["client_uuid"])
    summaries = await all_pages(catalog_api, headers, 2)

    full = await all_pages(catalog_api, headers, 2, include="sets")

    assert [row["id"] for row in full] == [row["id"] for row in summaries]
    assert len({row["id"] for row in full}) == 5
    for row in full:
        one = await catalog_api.client.get(f"/api/v1/workouts/{row['client_uuid']}", headers=headers)
        assert row == one.json()
    assert full[0]["exercises"][-1] == {"exercise_id": "preacher_curl", "sets": [], "superset": None}
    assert [row["heart_rate"] is not None for row in full] == [True, False, False, False, False]


async def test_include_sets_takes_the_range_and_leaves_imports_out(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    for day in (1, 2, 3):
        body = workout_body(client_uuid=uid(), started_at=f"2026-11-0{day}T00:00:00+00:00")
        await put_workout(catalog_api.client, headers, body)
    await put_import(
        catalog_api.client, headers, "rec-1", import_body(started_at="2026-11-02T09:00:00+00:00")
    )
    window = {"from": "2026-11-02T00:00:00+00:00", "to": "2026-11-03T00:00:00+00:00"}

    async def sources(**params: str) -> list[str]:
        response = await catalog_api.client.get("/api/v1/workouts", params=window | params, headers=headers)
        return [item.get("source", "whole workout") for item in response.json()["items"]]

    assert await sources() == ["imported", "app"]
    assert await sources(include="sets") == ["whole workout"]


async def test_include_sets_never_holds_another_persons_workout(catalog_api: Api) -> None:
    """The same client_uuid on both accounts: each one gets its own sets and heart rate only."""
    asha = await signed_in(catalog_api)
    ravi = await signed_in(catalog_api, "ravi@example.com")
    nobody = await signed_in(catalog_api, "new@example.com")
    body = workout_body()
    await save_heart_rate_to_account(catalog_api.client, asha)
    await put_workout(catalog_api.client, asha, body)
    await put_heart_rate(catalog_api.client, asha, "workout", body["client_uuid"])
    await put_workout(catalog_api.client, ravi, body | {"exercises": []})

    ashas = await all_pages(catalog_api, asha, 50, include="sets")
    ravis = await all_pages(catalog_api, ravi, 50, include="sets")

    assert [row["exercises"] for row in ashas] == [read_back(body["exercises"])]
    assert [(row["exercises"], row["heart_rate"]) for row in ravis] == [([], None)]
    assert await all_pages(catalog_api, nobody, 50, include="sets") == []


@pytest.mark.parametrize(
    ("query", "field"),
    [("include=sets&limit=51", "limit"), ("include=heart_rate", "include"), ("limit=201", "limit")],
)
async def test_a_page_too_long_or_an_unknown_include_is_422(catalog_api: Api, query: str, field: str) -> None:
    headers = await signed_in(catalog_api)

    response = await catalog_api.client.get(f"/api/v1/workouts?{query}", headers=headers)

    assert response.status_code == 422
    assert list(response.json()["error"]["fields"]) == [field]


async def test_include_sets_ends_a_page_before_it_holds_too_many_sets(
    catalog_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same start for all three, so the early end's cursor has to split equal times."""
    headers = await signed_in(catalog_api)
    for _ in range(3):
        await put_workout(catalog_api.client, headers, workout_body(client_uuid=uid()))
    everything = await all_pages(catalog_api, headers, 50, include="sets")
    sets = sum(len(exercise["sets"]) for exercise in everything[0]["exercises"])
    monkeypatch.setattr("app.services.workouts.MAX_FLAT_SETS", 2 * sets)

    first = await catalog_api.client.get("/api/v1/workouts?include=sets", headers=headers)

    assert first.json()["items"] == everything[:2]
    assert await all_pages(catalog_api, headers, 50, include="sets") == everything


async def test_include_sets_reads_any_page_in_the_same_number_of_queries(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    statements: list[str] = []
    event.listen(
        catalog_api.app.state.engine.sync_engine,
        "before_cursor_execute",
        lambda _c, _cur, statement, *_: statements.append(statement),
    )

    async def queries() -> int:
        statements.clear()
        await catalog_api.client.get("/api/v1/workouts?include=sets", headers=headers)
        return len(statements)

    await put_workout(catalog_api.client, headers, workout_body(client_uuid=uid()))
    one = await queries()
    for _ in range(4):
        await put_workout(catalog_api.client, headers, workout_body(client_uuid=uid()))

    assert await queries() == one


async def test_a_bad_cursor_is_422(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)

    response = await catalog_api.client.get("/api/v1/workouts?cursor=bm9wZQ", headers=headers)

    assert response.status_code == 422
    assert "cursor" in response.json()["error"]["fields"]


# --- C4 and personal records ---


async def test_delete_auto_reps_keeps_everything_else(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body("camera_corrected")
    await put_workout(catalog_api.client, headers, body)

    response = await catalog_api.client.delete(
        "/api/v1/me/auto-reps", headers=headers | {"Idempotency-Key": uid()}
    )

    assert response.status_code == 204
    stored = (await catalog_api.client.get(f"/api/v1/workouts/{body['client_uuid']}", headers=headers)).json()
    expected = [{**done, "auto_reps": None} for done in body["exercises"][0]["sets"]]
    assert stored["exercises"][0]["sets"] == expected


async def test_a_second_auto_reps_deletion_runs_again(catalog_api: Api) -> None:
    """Each deletion has its own key, so a later one is never answered from the replay cache."""
    headers = await signed_in(catalog_api)
    body = workout_body("camera_corrected")
    await catalog_api.client.delete("/api/v1/me/auto-reps", headers=headers | {"Idempotency-Key": uid()})
    await put_workout(catalog_api.client, headers, body)

    await catalog_api.client.delete("/api/v1/me/auto-reps", headers=headers | {"Idempotency-Key": uid()})

    async with catalog_api.db() as session:
        left = await session.scalar(select(func.count()).where(WorkoutSet.auto_reps.is_not(None)))
    assert left == 0


def job_context(api: Api) -> dict[str, Any]:
    return {"sessionmaker": api.app.state.sessionmaker, "valid_reps": (1, 12), "redis": api.app.state.redis}


async def test_each_change_queues_a_records_rebuild_that_computes_them(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    await put_workout(catalog_api.client, headers, workout_body())

    await refresh_progress_records(job_context(catalog_api), await my_id(catalog_api, headers), 1)

    assert await catalog_api.app.state.redis.zcard("arq:queue") == 1
    async with catalog_api.db() as session:
        rows = (await session.execute(select(ProgressRecord.record_type, ProgressRecord.value))).all()
    assert sorted((kind, float(value)) for kind, value in rows) == [
        ("best_e1rm", 30.0),  # 22.5 kg x 10, Epley (an estimate)
        ("best_e1rm", 79.17),  # 62.5 kg x 8
        ("heaviest_set", 22.5),
        ("heaviest_set", 62.5),
    ]


async def test_delete_auto_reps_touches_only_the_callers_sets(catalog_api: Api) -> None:
    asha = await signed_in(catalog_api, "asha@example.com")
    ravi = await signed_in(catalog_api, "ravi@example.com")
    await put_workout(catalog_api.client, asha, workout_body("camera_corrected"))

    await catalog_api.client.delete("/api/v1/me/auto-reps", headers=ravi)

    async with catalog_api.db() as session:
        kept = await session.scalar(select(func.count()).where(WorkoutSet.auto_reps.is_not(None)))
    assert kept == 3


async def test_a_backlog_of_rebuilds_collapses_to_the_newest(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    user_id = await my_id(catalog_api, headers)
    await put_workout(catalog_api.client, headers, workout_body())
    await put_workout(catalog_api.client, headers, workout_body(name="Edited"))
    ctx = job_context(catalog_api)

    await refresh_progress_records(ctx, user_id, 1)  # a newer change (2) is queued
    skipped = await count(catalog_api, ProgressRecord)
    await refresh_progress_records(ctx, user_id, 2)

    assert await catalog_api.app.state.redis.zcard("arq:queue") == 2
    assert skipped == 0
    assert await count(catalog_api, ProgressRecord) == 4


async def test_a_failing_rebuild_logs_no_values_or_ids(
    catalog_api: Api, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    headers = await signed_in(catalog_api)
    user_id = await my_id(catalog_api, headers)

    async def broken(*args: Any) -> None:
        raise RuntimeError(f"insert failed for {user_id}: kg=62.5 reps=8")

    monkeypatch.setattr("app.worker.jobs.progress.refresh_records", broken)

    with pytest.raises(ProgressRebuildFailed) as error:
        await refresh_progress_records(job_context(catalog_api), user_id, 1)

    assert str(error.value) == "RuntimeError"  # what arq logs for a failed job
    assert user_id not in caplog.text
    assert "62.5" not in caplog.text


async def test_more_than_100_workout_writes_a_day_are_429(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    user_id = await my_id(catalog_api, headers)
    redis = catalog_api.app.state.redis
    for _ in range(99):  # 99 writes earlier today
        await rate_limit.retry_after(redis, f"sync_day:{user_id}", 100, 24 * 3600)
    body = workout_body()

    hundredth = await put_workout(catalog_api.client, headers, body)
    one_too_many = await put_sets(catalog_api.client, headers, body)

    assert hundredth.status_code == 201
    assert one_too_many.status_code == 429
    assert error_code(one_too_many) == "rate_limited"
    assert 1 <= int(one_too_many.headers["Retry-After"]) <= 24 * 3600


# --- replay cache (ARCHITECTURE §8) ---


async def replay_values(api: Api, user_id: str) -> dict[str, bytes]:
    redis = api.app.state.redis
    return {key.decode(): await redis.get(key) async for key in redis.scan_iter(match=f"idem:{user_id}:*")}


async def test_the_replay_cache_holds_only_body_hashes(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    user_id = await my_id(catalog_api, headers)
    body = workout_body("camera_corrected")
    key = f"idem:{user_id}:{body['client_uuid']}"

    await put_workout(catalog_api.client, headers, body)
    after_upload = await replay_values(catalog_api, user_id)
    await put_sets(catalog_api.client, headers, body)
    after_sets = await replay_values(catalog_api, user_id)

    assert list(after_upload) == [f"{key}:workout"]
    assert list(after_sets) == [f"{key}:sets"]  # each write forgets the other's hash
    assert all(len(value) == 64 for value in [*after_upload.values(), *after_sets.values()])  # a sha256 only


async def test_upper_and_lower_case_ids_are_one_workout_and_one_key(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    user_id = await my_id(catalog_api, headers)
    body = workout_body()
    upper = body | {"client_uuid": body["client_uuid"].upper()}

    first = await put_workout(catalog_api.client, headers, upper)
    second = await put_workout(catalog_api.client, headers, body)

    assert (first.status_code, second.status_code) == (201, 200)
    assert first.json()["id"] == second.json()["id"]
    assert list(await replay_values(catalog_api, user_id)) == [
        f"idem:{user_id}:{body['client_uuid']}:workout"
    ]


async def test_a_repeated_upload_after_other_sets_is_applied_again(catalog_api: Api) -> None:
    """C1, then a C2 with other sets, then the first C1 again: the sets go back to C1's (no stale replay)."""
    headers = await signed_in(catalog_api)
    body = workout_body()
    other = workout_body()
    other["exercises"][0]["sets"] = other["exercises"][0]["sets"][:1]
    await put_workout(catalog_api.client, headers, body)
    await put_sets(catalog_api.client, headers, other)

    again = await put_workout(catalog_api.client, headers, body)

    assert again.status_code == 200
    assert await count(catalog_api, WorkoutSet) == 5


async def test_a_repeated_upload_answers_from_the_database(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = workout_body()
    first = await put_workout(catalog_api.client, headers, body)
    sets = await put_sets(catalog_api.client, headers, body)

    again = await put_workout(catalog_api.client, headers, body)
    sets_again = await put_sets(catalog_api.client, headers, body)

    assert again.status_code == sets_again.status_code == 200
    assert again.json() | {"received_at": None} == first.json() | {"received_at": None}
    assert sets_again.json() == sets.json()


async def test_a_delete_waits_for_a_running_upload_of_the_workout(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    user_id = await my_id(catalog_api, headers)
    body = workout_body()
    await put_workout(catalog_api.client, headers, body)
    running = catalog_api.app.state.redis.lock(f"idem-lock:{user_id}:{body['client_uuid']}", timeout=10)
    await running.acquire()

    delete = asyncio.create_task(
        catalog_api.client.delete(f"/api/v1/workouts/{body['client_uuid']}", headers=headers)
    )
    await asyncio.sleep(0.3)
    waited = not delete.done()
    await running.release()

    assert waited
    assert (await delete).status_code == 204
    assert await count(catalog_api, UserWorkout) == 0


async def test_delete_auto_reps_forgets_the_remembered_uploads(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    user_id = await my_id(catalog_api, headers)
    await put_workout(catalog_api.client, headers, workout_body("camera_corrected"))

    await catalog_api.client.delete("/api/v1/me/auto-reps", headers=headers)

    assert await replay_values(catalog_api, user_id) == {}


async def test_two_uploads_at_once_make_one_workout_without_redis_help(
    catalog_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The database alone (the unique key and the row lock) stops a copy, with no lock or replay in Redis."""

    @asynccontextmanager
    async def no_lock(*args: Any) -> AsyncIterator[None]:
        yield

    async def no_replay(*args: Any) -> Any:
        return await args[5]()  # apply_once's `run`

    monkeypatch.setattr("app.api.v1.workouts.workout_lock", no_lock)
    monkeypatch.setattr("app.api.v1.workouts.apply_once", no_replay)
    headers = await signed_in(catalog_api)
    body = workout_body()

    responses = await asyncio.gather(*(put_workout(catalog_api.client, headers, body) for _ in range(2)))

    assert sorted(response.status_code for response in responses) == [200, 201]
    assert await count(catalog_api, UserWorkout) == 1
    assert await count(catalog_api, WorkoutSet) == 5


FAR_OFF = "9999-12-31T23:00:00-18:00"


@pytest.mark.parametrize(
    "query",
    [
        {"to": FAR_OFF},
        {"from": FAR_OFF},
        {"cursor": bookmark(datetime(9999, 12, 31, 23, tzinfo=timezone(-timedelta(hours=18))), uuid.uuid4())},
        {"cursor": bookmark(datetime(1, 1, 1, tzinfo=timezone(timedelta(hours=18))), uuid.uuid4())},
        {"cursor": bookmark(datetime(2100, 1, 1, tzinfo=UTC), uuid.uuid4())},
    ],
)
async def test_far_off_times_in_history_reads_are_422(catalog_api: Api, query: dict[str, str]) -> None:
    headers = await signed_in(catalog_api)

    response = await catalog_api.client.get("/api/v1/workouts", params=query, headers=headers)

    assert response.status_code == 422
    assert error_code(response) == "validation_failed"
