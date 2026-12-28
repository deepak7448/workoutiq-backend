"""The phone's own sync payloads (`SyncService.payload()`) against C1 to C3 (API.md §4).

Uses the hand-written workouts in tests/contract/fixtures/sync (see its README); the phone's own requests are
in test_phone_sync.py. The other payloads here are built the way the phone builds them: Freezed `toJson`
(every field, nulls included) filtered by the `export_whitelist` of the phone's own
`assets/data/sync_privacy.json`."""

import json
import math
import re
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from httpx import Response

from app.services import rate_limit
from tests.conftest import Api
from tests.contract.test_error_bodies import assert_error
from tests.contract.test_phone_models import dart_fields, problems
from tests.helpers import flat_sets, put_sets, put_workout, read_back, signed_in, sync_fixtures
from tests.integration.test_auth import suspend

pytestmark = pytest.mark.contract

FIXTURES = sync_fixtures()
MOBILE = Path(__file__).resolve().parents[3] / "workoutiq-mobile"
WHITELIST = json.loads((MOBILE / "assets" / "data" / "sync_privacy.json").read_text())["export_whitelist"]
API_ERROR_DART = (MOBILE / "lib" / "app" / "data" / "api" / "api_error.dart").read_text()
FIELD_RULES_DART = (MOBILE / "lib" / "app" / "core" / "field_rules.dart").read_text()
API_MD = (Path(__file__).resolve().parents[2] / "docs" / "API.md").read_text()
EMAIL = "asha@example.com"


@pytest.mark.parametrize("name", FIXTURES)
async def test_every_phone_payload_syncs(catalog_api: Api, name: str) -> None:
    headers = await signed_in(catalog_api)
    body = FIXTURES[name]
    path = f"/api/v1/workouts/{body['client_uuid']}"

    created = await put_workout(catalog_api.client, headers, body)
    repeated = await put_workout(catalog_api.client, headers, body)
    sets = await put_sets(catalog_api.client, headers, body)
    stored = await catalog_api.client.get(path, headers=headers)
    deleted = [await catalog_api.client.delete(path, headers=headers) for _ in range(2)]

    assert (created.status_code, repeated.status_code, sets.status_code) == (201, 200, 200), created.text
    assert created.json()["id"] == repeated.json()["id"] == sets.json()["workout_id"]
    assert [row["client_uuid"] for row in sets.json()["sets"]] == [
        done["client_uuid"] for x in body["exercises"] for done in x["sets"]
    ]
    # What comes back is what was sent, in the phone's own field names.
    workout = stored.json()
    assert workout["exercises"] == read_back(body["exercises"])
    assert {key: workout[key] for key in ("client_uuid", "routine_id", "name", "duration_s", "notes")} == {
        key: body[key] for key in ("client_uuid", "routine_id", "name", "duration_s", "notes")
    }
    # The same moment and offset ("+00:00" comes back as "Z", which the phone's DateTime.parse reads too).
    sent, back = datetime.fromisoformat(body["started_at"]), datetime.fromisoformat(workout["started_at"])
    assert (back, back.utcoffset()) == (sent, sent.utcoffset())
    assert [response.status_code for response in deleted] == [204, 204]


def phone_rows(workout: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    exercises = workout["exercises"]
    return [
        ("LoggedWorkout", workout),
        *(("LoggedExercise", x) for x in exercises),
        *(("LoggedSet", done) for x in exercises for done in x["sets"]),
    ]


async def test_the_phone_models_read_a_downloaded_workout(catalog_api: Api) -> None:
    """After a reinstall the phone reads history back (D-10 recommendation) with its LoggedWorkout model."""
    headers = await signed_in(catalog_api)
    body = FIXTURES["skipped_set"]
    await put_workout(catalog_api.client, headers, body)

    workout = (
        await catalog_api.client.get(f"/api/v1/workouts/{body['client_uuid']}", headers=headers)
    ).json()

    assert set().union(*(problems("person.dart", model, row) for model, row in phone_rows(workout))) == set()


# --- payloads built as the phone builds them ---


def new_uuid() -> str:
    return str(uuid.uuid4())


def logged_set(kg: float, reps: int | None = None, **changes: Any) -> dict[str, Any]:
    """`LoggedSet.toJson()`. A set made by `AwSession.loggedOf`: a skipped one is `LoggedSet(kg: kgValue)`; a
    logged one has reps and the client_uuid made when it was logged."""
    done = reps is not None
    row = {
        "kg": kg,
        "reps": reps,
        "done": done,
        "method": "manual",
        "confidence": None,
        "corrected": False,
        "auto_reps": None,
        "client_uuid": new_uuid() if done else None,
    }
    return row | changes


def logged_workout(**changes: Any) -> dict[str, Any]:
    """`LoggedWorkout.toJson()` after `WorkoutService.finish` + `SyncService.prepare` (blank notes → null)."""
    row = {
        "id": "w_m4x7k2p9q1",  # AwStore.newId: "w_" + microseconds in base 36
        "routine_id": "ul_upper_a",
        "name": "Upper A",
        "started_at": "2026-11-08T18:30:00+05:30",  # isoLocal(): seconds and the device's offset
        "duration_s": 3840,
        "exercises": [  # a superset of two
            {
                "exercise_id": "flat_bench_press",
                "sets": [logged_set(60.0, 8), logged_set(62.5, 6)],
                "superset": 1,
            },
            {"exercise_id": "push_up", "sets": [logged_set(0.0, 12), logged_set(0.0)], "superset": 1},
        ],
        "notes": None,
        "pending_sync": False,
        "client_uuid": new_uuid(),
        "heart_rate": None,
    }
    return row | changes


def payload(workout: dict[str, Any]) -> dict[str, Any]:
    """`SyncService.payload()`: the whitelisted workout keys (not heart_rate, sync_status or exercises), then
    each exercise's id, its superset when it is in one, and its sets' whitelisted keys."""
    skipped = {"heart_rate", "sync_status", "exercises"}
    out = {key: workout[key] for key in WHITELIST["workout"] if key in workout and key not in skipped}
    out["exercises"] = [
        {
            "exercise_id": x["exercise_id"],
            **({"superset": x["superset"]} if x.get("superset") is not None else {}),
            "sets": [{key: done[key] for key in WHITELIST["set"] if key in done} for done in x["sets"]],
        }
        for x in workout["exercises"]
    ]
    return out


def test_the_builder_matches_the_phone_models() -> None:
    """Guards the builder above: it writes exactly the fields of the phone's Freezed models."""
    workout = logged_workout()

    assert set(workout) == set(dart_fields("person.dart", "LoggedWorkout"))
    assert set(workout["exercises"][0]) == set(dart_fields("person.dart", "LoggedExercise"))
    assert set(logged_set(60.0, 8)) == set(dart_fields("person.dart", "LoggedSet"))


@pytest.mark.parametrize("name", FIXTURES)
def test_each_fixture_has_the_payload_keys(name: str) -> None:
    """The fixtures are hand-written, so check they hold exactly what payload() sends."""
    fixture = FIXTURES[name]

    assert set(fixture) == set(payload(logged_workout()))
    assert all(set(row) == set(WHITELIST["set"]) for x in fixture["exercises"] for row in x["sets"])


# The offsets isoLocal() writes: half and three-quarter hours, west of UTC, UTC itself, the widest.
OFFSETS = ["+05:30", "+05:45", "-03:30", "+00:00", "-10:00", "+14:00"]


@pytest.mark.parametrize("offset", OFFSETS)
async def test_create_edit_delete_as_the_engine_sends_them(catalog_api: Api, offset: str) -> None:
    """C1 + C2 on save, the same two on an edit (same client_uuid), then C3 with the deletion's own key."""
    headers = await signed_in(catalog_api)
    workout = logged_workout(started_at=f"2026-11-08T18:30:00{offset}")
    path = f"/api/v1/workouts/{workout['client_uuid']}"

    created = await put_workout(catalog_api.client, headers, payload(workout))
    synced = await put_sets(catalog_api.client, headers, payload(workout))
    assert (created.status_code, synced.status_code) == (201, 200), created.text
    server_id = created.json()["id"]
    assert str(uuid.UUID(server_id)) == server_id  # the phone keeps it as serverId
    assert created.json()["local_id"] == workout["id"]
    assert [row["client_uuid"] for row in synced.json()["sets"]] == [
        row["client_uuid"] for row in flat_sets(payload(workout))
    ]

    # An edit on this phone: a note, one set corrected, one removed, one added.
    bench = workout["exercises"][0]["sets"]
    bench[0] |= {"kg": 65.0, "corrected": True}
    bench.pop(1)
    bench.append(logged_set(62.5, 5))
    workout["notes"] = "Felt strong"
    edited = await put_workout(catalog_api.client, headers, payload(workout))
    resynced = await put_sets(catalog_api.client, headers, payload(workout))
    stored = (await catalog_api.client.get(path, headers=headers)).json()
    assert (edited.status_code, resynced.status_code) == (200, 200), edited.text
    assert edited.json()["id"] == resynced.json()["workout_id"] == server_id
    assert stored["exercises"] == read_back(payload(workout)["exercises"])
    assert stored["notes"] == "Felt strong"
    assert stored["started_at"].endswith("Z" if offset == "+00:00" else offset)

    deletion = {"Idempotency-Key": new_uuid()}  # SyncDeletion.id
    deleted = [await catalog_api.client.delete(path, headers=headers | deletion) for _ in range(2)]
    assert [response.status_code for response in deleted] == [204, 204]


# --- status mapping: the server's answer → the phone's SyncOutcome ---


# `ApiError.endsSignIn`: the codes that end the sign-in; `token_expired` does too when the refresh gets it.
ENDS_SIGN_IN = re.search(r"endsSignIn = \{([^}]*)\}", API_ERROR_DART)


def phone_outcome(status: int, code: str) -> str:
    """What the sync does with an answer: `ApiError.fromAnswer`, then `SyncService` (stop and log in, try
    later, or keep the record here as refused)."""
    assert ENDS_SIGN_IN, "endsSignIn is gone from api_error.dart"
    if code in [*re.findall(r"\w+", ENDS_SIGN_IN.group(1)), "token_expired"]:
        return "signedOut"
    return "server" if status >= 500 or code == "rate_limited" else "invalid"


def documented_outcome(code: str) -> str:
    """API.md §2's "Phone sync maps to" column for `code`."""
    row = re.search(rf"^\| \d{{3}} \| `{code}` \|.*\| ([^|]*) \|$", API_MD, re.MULTILINE)
    assert row, f"{code} is not in API.md §2"
    outcome = re.search(r"ok|offline|server|signedOut|invalid", row.group(1))
    assert outcome, f"API.md §2 maps {code} to no sync outcome"
    return outcome.group(0)


Trigger = Callable[[Api, pytest.MonkeyPatch], Awaitable[Response]]


async def unauthenticated(api: Api, _: pytest.MonkeyPatch) -> Response:
    return await put_workout(api.client, {}, payload(logged_workout()))


async def account_suspended(api: Api, _: pytest.MonkeyPatch) -> Response:
    headers = await signed_in(api, EMAIL)
    await suspend(api, EMAIL)
    return await put_workout(api.client, headers, payload(logged_workout()))


async def payload_too_large(api: Api, _: pytest.MonkeyPatch) -> Response:
    headers = await signed_in(api)
    return await put_workout(api.client, headers, payload(logged_workout(notes="x" * 5_000_001)))


async def validation_failed(api: Api, _: pytest.MonkeyPatch) -> Response:
    headers = await signed_in(api)
    return await put_workout(api.client, headers, payload(logged_workout(duration_s=86_401)))


async def client_uuid_mismatch(api: Api, _: pytest.MonkeyPatch) -> Response:
    headers = await signed_in(api)
    return await api.client.put(
        f"/api/v1/workouts/{new_uuid()}", json=payload(logged_workout()), headers=headers
    )


async def workout_not_synced(api: Api, _: pytest.MonkeyPatch) -> Response:
    headers = await signed_in(api)
    return await put_sets(api.client, headers, payload(logged_workout()))


async def rate_limited(api: Api, _: pytest.MonkeyPatch) -> Response:
    headers = await signed_in(api)
    user_id = (await api.client.get("/api/v1/me", headers=headers)).json()["id"]
    for _request in range(120):  # a full sync window (ARCHITECTURE §9) without 120 uploads
        await rate_limit.retry_after(api.app.state.redis, f"sync:{user_id}", 120, 60)
    return await put_workout(api.client, headers, payload(logged_workout()))


async def unavailable(api: Api, monkeypatch: pytest.MonkeyPatch) -> Response:
    async def refused(*args: Any, **kwargs: Any) -> Any:
        raise ConnectionRefusedError("database down")

    headers = await signed_in(api)
    monkeypatch.setattr("app.repositories.workouts.upsert_workout", refused)
    return await put_workout(api.client, headers, payload(logged_workout()))


STATUS_CASES = [
    (401, "unauthenticated", unauthenticated),
    (403, "account_suspended", account_suspended),
    (413, "payload_too_large", payload_too_large),
    (422, "validation_failed", validation_failed),
    (422, "client_uuid_mismatch", client_uuid_mismatch),
    (422, "workout_not_synced", workout_not_synced),
    (429, "rate_limited", rate_limited),
    (503, "unavailable", unavailable),
]


@pytest.mark.parametrize(
    ("status", "code", "trigger"), STATUS_CASES, ids=lambda value: getattr(value, "__name__", None)
)
async def test_each_sync_error_maps_to_the_documented_phone_outcome(
    catalog_api: Api, monkeypatch: pytest.MonkeyPatch, status: int, code: str, trigger: Trigger
) -> None:
    response = await trigger(catalog_api, monkeypatch)

    assert_error(response, status, code)
    if status in (429, 503):  # the phone retries; the server says when
        assert int(response.headers["Retry-After"]) > 0
    assert phone_outcome(status, code) == documented_outcome(code)


# --- what the phone's UI can save against the server's bounds (API.md §4.3) ---


def phone_limits() -> dict[str, int]:
    """`FieldLimits`: the most each field of the app takes (`maxWorkoutS = 24 * 60 * 60`)."""
    block = re.search(r"class FieldLimits \{(.*?)\n\}", FIELD_RULES_DART, re.DOTALL)
    assert block, "FieldLimits is gone from field_rules.dart"
    return {
        name: math.prod(int(number) for number in product.split("*"))
        for name, product in re.findall(r"(\w+) = ([\d* ]+)[,;]", block.group(1))
    }


def longest(openapi: dict[str, Any], schema: str, field: str) -> int:
    """The longest text a request field takes."""
    prop = openapi["components"]["schemas"][schema]["properties"][field]
    (length,) = [kind["maxLength"] for kind in [prop, *prop.get("anyOf", [])] if "maxLength" in kind]
    return int(length)


async def test_the_phone_saves_nothing_over_the_servers_limits(api: Api, openapi: dict[str, Any]) -> None:
    """Every field of the app that the server limits stops at the same number, so a saved record is never
    refused for its size."""
    phone = phone_limits()
    workout = (await api.client.get("/api/v1/meta/app-config")).json()["limits"]["workout"]
    schemas = openapi["components"]["schemas"]

    assert (phone["maxKg"], phone["maxReps"], phone["maxWorkoutS"]) == (
        workout["max_kg"],
        workout["max_reps"],
        workout["max_duration_s"],
    )
    assert (phone["maxExercises"], phone["maxSets"]) == (
        workout["max_exercises"],
        workout["max_sets_per_exercise"],
    )
    assert phone["routineName"] == longest(openapi, "WorkoutUpload", "name")
    assert phone["routineName"] == longest(openapi, "RoutineUpload", "name")
    assert phone["repsText"] == longest(openapi, "RoutineExerciseUpload", "reps")
    assert phone["workoutNote"] == longest(openapi, "WorkoutUpload", "notes")
    assert phone["importedNote"] == longest(openapi, "ImportedUpload", "note")
    assert phone["waterGlasses"] == schemas["WaterUpdate"]["properties"]["glasses"]["maximum"]


def test_the_phones_estimate_of_a_routine_fits(openapi: dict[str, Any]) -> None:
    source = (MOBILE / "lib/app/modules/workouts/support/wk_format.dart").read_text()
    most = re.search(r"int estimateMinutes\(.*?\.clamp\(\d+, (\d+)\)", source, re.DOTALL)
    assert most, "estimateMinutes has no upper bound"

    limit = openapi["components"]["schemas"]["RoutineUpload"]["properties"]["estimated_minutes"]["maximum"]
    assert int(most.group(1)) <= limit
