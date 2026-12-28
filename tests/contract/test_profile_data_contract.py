"""Phase 5: can what the phone keeps in its "Saved to your account" group (sync_privacy.json storage
`account`: profile, onboarding answers, active program, routines, favourites, weight, measurements, food and
water logs) be uploaded without loss, and do the server's answers map back onto it? (API.md §5, §7, §10, §11,
§12, §20.)

The requests the phone's sync really sends are in test_phone_sync.py. The bodies here are built from the
phone's own models and stores (program.dart `Routine`, person.dart `UserProfile`, `FoodLogEntry`,
`WeightEntry`; log_service.dart keeps measurements as `{date, <field>_cm}` rows and water as
`{date: glasses}`)."""

import json
import re
import uuid
from datetime import date
from pathlib import Path
from typing import Any, get_args

import pytest
from httpx import Response

from app.models.configuration import ConfigKey
from app.schemas.progress import RecordType, RecoveryStatus
from app.services import rate_limit
from app.services.progress import refresh_records
from tests.conftest import Api
from tests.contract.test_error_bodies import assert_error
from tests.contract.test_phone_models import dart_fields, problems
from tests.contract.test_sync_contract import API_MD, documented_outcome, phone_outcome
from tests.helpers import plan_limits_on, put_workout, signed_in
from tests.integration.test_auth import suspend
from tests.integration.test_uploads import image_bytes, run_check

pytestmark = pytest.mark.contract

MOBILE = Path(__file__).resolve().parents[3] / "workoutiq-mobile"
ASSETS = MOBILE / "assets" / "data"
MODULES = MOBILE / "lib" / "app" / "modules"
PROGRESS_MATH = (MODULES / "progress" / "support" / "progress_math.dart").read_text()
# The prototype's sample person: realistic values (the phone doesn't ship them).
DEMO = json.loads((MOBILE.parent / "fitzone-design" / "data" / "demo.json").read_text())
EMAIL = "asha@example.com"
DAY = "2026-12-03"
ROUTINES = "/api/v1/me/routines"
MEALS = "/api/v1/nutrition/meals"
REPS = "8–12"  # noqa: RUF001 (the phone writes rep ranges with an en dash)


def ik() -> dict[str, str]:
    return {"Idempotency-Key": str(uuid.uuid4())}


# --- the phone's stored shapes ---


def routine_exercise(exercise_id: str, **changes: Any) -> dict[str, Any]:
    """`RoutineExercise.toJson()` of an exercise in superset 1 (toJson leaves out a null superset)."""
    row = {
        "exercise_id": exercise_id,
        "sets": 3,
        "reps": REPS,
        "rest_s": 60,
        "notes": None,
        "kg": 25.0,
        "superset": 1,
    }
    return row | changes


def phone_routine(**changes: Any) -> dict[str, Any]:
    """`Routine.toJson()` of a custom routine as routine_builder_controller.dart save() makes it: an
    `isoLocal` time, weekdays in week order."""
    routine = {
        "id": "r_m1k2x9",
        "name": "My arm day",
        "focus": "",
        "estimated_minutes": 25,
        "exercises": [routine_exercise("preacher_curl"), routine_exercise("rope_pushdown", kg=None)],
        "created_at": "2026-12-08T01:30:00+05:30",
        "days": ["mon", "sat"],
        "source_routine_id": None,
    }
    return routine | changes


def phone_food_entry() -> dict[str, Any]:
    """`FoodLogEntry.toJson()` of an entry made with NutritionLog.add."""
    return {
        "id": "fl_1733800000000000_0",
        "meal": "lunch",
        "food_id": "paneer",
        "portion_id": "cube",
        "quantity": 2.0,
        "logged_at": f"{DAY}T13:05:00",  # no offset: sync_kinds.dart withOffset adds it when sending
    }


def meal_upload(entry: dict[str, Any], offset: str = "+05:30") -> dict[str, Any]:
    """A FoodLogEntry as POST takes it: `id` → client_id, the day from loggedAt's prefix and loggedAt with the
    phone's offset. (The phone itself uses PUT: test_phone_sync.py.)"""
    return {
        "client_id": entry["id"],
        "eaten_on": entry["logged_at"][:10],
        "meal": entry["meal"],
        "food_id": entry["food_id"],
        "portion_id": entry["portion_id"],
        "quantity": entry["quantity"],
        "logged_at": entry["logged_at"] + offset,
    }


def without(row: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {key: value for key, value in row.items() if key not in keys}


def test_the_builders_match_the_phone_models() -> None:
    assert set(phone_routine()) == set(dart_fields("program.dart", "Routine"))
    assert set(routine_exercise("preacher_curl")) == set(dart_fields("program.dart", "RoutineExercise"))
    assert set(phone_food_entry()) == set(dart_fields("person.dart", "FoodLogEntry"))


GOAL_FIELDS = (
    "goal",
    "experience",
    "activity_level",
    "days_per_week",
    "workout_minutes",
    "equipment_preset",
    "equipment_ids",
    "diet_type",
    "diet_modifiers",
)
PROFILE_FIELDS = ("date_of_birth", "height_cm", "gender", "anatomical_model", "units")


def test_goals_and_profile_take_the_phone_profile_names() -> None:
    """The onboarding answers go up as UserProfile.toJson() stores them; only `name` is renamed."""
    phone = set(dart_fields("person.dart", "UserProfile"))

    assert phone - {*GOAL_FIELDS, *PROFILE_FIELDS} == {"name"}  # → full_name


async def test_every_diet_choice_of_the_app_can_be_saved(catalog_api: Api) -> None:
    fields = json.loads((ASSETS / "onboarding.json").read_text())["fields"]
    diets, modifiers = ([o["id"] for o in fields[key]["options"]] for key in ("diet_type", "diet_modifiers"))
    headers = await signed_in(catalog_api)
    goals = {
        "goal": "fat_loss",
        "experience": "beginner",
        "days_per_week": 3,
        "workout_minutes": 45,
        "equipment_preset": "bodyweight_only",
        "equipment_ids": ["bodyweight"],
        "diet_modifiers": modifiers,
    }

    for diet in diets:
        saved = await catalog_api.client.put(
            "/api/v1/me/goals", json=goals | {"diet_type": diet}, headers=headers
        )
        assert saved.status_code == 200, saved.json()
    me = (await catalog_api.client.get("/api/v1/me", headers=headers)).json()

    assert me["goals"]["diet_modifiers"] == modifiers


# --- routines (API.md §7) ---


async def test_a_phone_routine_round_trips(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    routine = phone_routine()
    path = f"{ROUTINES}/{routine['id']}"

    sent = [await catalog_api.client.put(path, json=routine, headers=headers | ik()) for _ in range(2)]
    stored = (await catalog_api.client.get(ROUTINES, headers=headers)).json()

    assert [response.status_code for response in sent] == [201, 200]  # a repeat replaces, never a copy
    assert len(stored) == 1
    assert problems("program.dart", "Routine", stored[0]) == set()
    assert without(stored[0], "created_at", "updated_at") == without(routine, "created_at")


async def test_a_routine_edit_and_a_repeated_delete(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    routine = phone_routine()
    path = f"{ROUTINES}/{routine['id']}"
    await catalog_api.client.put(path, json=routine, headers=headers)

    edited = await catalog_api.client.put(path, json=routine | {"name": "Arms"}, headers=headers)
    deleted = [await catalog_api.client.delete(path, headers=headers | ik()) for _ in range(2)]

    assert (edited.status_code, edited.json()["name"]) == (200, "Arms")
    assert [response.status_code for response in deleted] == [204, 204]


async def test_a_routine_keeps_the_local_day_it_was_made_on(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    routine = phone_routine()

    response = await catalog_api.client.put(f"{ROUTINES}/{routine['id']}", json=routine, headers=headers)

    assert response.json()["created_at"] == routine["created_at"]  # the phone's own offset


async def test_a_fourth_routine_on_the_free_plan_is_premium_required(catalog_api: Api) -> None:
    await plan_limits_on(catalog_api)
    headers = await signed_in(catalog_api)
    for number in range(3):
        await catalog_api.client.put(f"{ROUTINES}/r_{number}", json=phone_routine(), headers=headers)

    response = await catalog_api.client.put(f"{ROUTINES}/r_3", json=phone_routine(), headers=headers)

    assert_error(response, 403, "premium_required")


def test_the_phone_keeps_a_routine_the_plan_has_no_room_for() -> None:
    """403 is also `account_suspended`, so the phone goes by the code: this one refuses only that record."""
    row = re.search(r"^\| 403 \| `premium_required` \|.*$", API_MD, re.MULTILINE)

    assert row
    assert "don't retry; keep the item local" in row.group(0)
    assert phone_outcome(403, "premium_required") == "invalid"


# --- favourites (API.md §7) ---


async def test_favourites_round_trip(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    favourites = DEMO["favourites"]["exercise_ids"]  # UserService.favourites, oldest first
    first = f"/api/v1/me/favorites/{favourites[0]}"

    added = [
        await catalog_api.client.put(f"/api/v1/me/favorites/{exercise}", headers=headers)
        for exercise in [*favourites, favourites[0]]
    ]
    stored = (await catalog_api.client.get("/api/v1/me/favorites", headers=headers)).json()
    removed = [await catalog_api.client.delete(first, headers=headers) for _ in range(2)]

    assert {response.status_code for response in added} == {204}
    assert stored == favourites[::-1]  # newest first: the phone reverses it
    assert [response.status_code for response in removed] == [204, 204]


async def test_a_favourite_not_in_the_catalogue_is_not_a_404(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)

    response = await catalog_api.client.put("/api/v1/me/favorites/retired_exercise", headers=headers)

    assert "exercise_id" in assert_error(response, 422, "validation_failed")["fields"]


# --- goals, profile, active program (API.md §5) ---


async def test_the_onboarding_answers_round_trip(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    goals = {key: DEMO["user"][key] for key in GOAL_FIELDS}
    program = {"program_id": DEMO["active_program_id"]}

    saved = await catalog_api.client.put("/api/v1/me/goals", json=goals, headers=headers)
    chosen = await catalog_api.client.put("/api/v1/me/active-program", json=program, headers=headers)
    me = (await catalog_api.client.get("/api/v1/me", headers=headers)).json()

    assert (saved.status_code, chosen.status_code) == (200, 200)
    assert me["goals"] == goals
    assert me["profile"]["active_program_id"] == program["program_id"]


ONBOARDING = json.loads((ASSETS / "onboarding.json").read_text())
GENDER_CHOICES = [option["id"] for option in ONBOARDING["fields"]["gender"]["options"]]


@pytest.mark.parametrize("gender", GENDER_CHOICES)
async def test_every_gender_answer_is_accepted(api: Api, gender: str) -> None:
    headers = await signed_in(api)

    response = await api.client.patch("/api/v1/me/profile", json={"gender": gender}, headers=headers)

    assert response.status_code == 200, response.text
    assert response.json()["gender"] == gender  # kept as answered


# --- food and water (API.md §10) ---


async def test_a_food_entry_round_trips(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = meal_upload(phone_food_entry())
    key = ik()

    sent = [await catalog_api.client.post(MEALS, json=body, headers=headers | key) for _ in range(2)]
    new_key = await catalog_api.client.post(MEALS, json=body, headers=headers | ik())
    stored = (await catalog_api.client.get(MEALS, params={"date": DAY}, headers=headers)).json()

    assert [response.status_code for response in sent] == [201, 201]  # a replay answers as the first did
    assert new_key.status_code == 200  # the client_id is already logged: the entry as stored
    assert sent[0].json() == sent[1].json() == new_key.json()
    assert len(stored["items"]) == 1
    assert without(
        stored["items"][0], "logged_at", "updated_at", "grams", "kcal", "protein_g", "carbs_g", "fat_g"
    ) == without(body, "logged_at")
    assert stored["items"][0]["grams"] == 32.0  # portion grams x quantity (progress.json entry_grams)


async def test_a_food_edit_and_a_repeated_delete(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    body = meal_upload(phone_food_entry())
    await catalog_api.client.post(MEALS, json=body, headers=headers | ik())
    path = f"{MEALS}/{body['client_id']}"

    edited = await catalog_api.client.put(
        path, json=without(body, "client_id") | {"quantity": 3.5}, headers=headers
    )
    deleted = [await catalog_api.client.delete(path, headers=headers | ik()) for _ in range(2)]

    assert (edited.status_code, edited.json()["quantity"]) == (200, 3.5)
    assert [response.status_code for response in deleted] == [204, 204]


async def test_a_reused_key_with_another_body_is_invalid_on_the_phone(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api) | ik()
    body = meal_upload(phone_food_entry())
    await catalog_api.client.post(MEALS, json=body, headers=headers)

    response = await catalog_api.client.post(MEALS, json=body | {"client_id": "fl_2"}, headers=headers)

    assert_error(response, 422, "idempotency_key_reused")
    assert phone_outcome(422, "idempotency_key_reused") == documented_outcome("idempotency_key_reused")


async def test_the_daily_food_cap_is_retried_later(catalog_api: Api) -> None:
    """`limits.daily.new_meals` new entries per person in any 24 h → 429, which the phone retries."""
    headers = await signed_in(catalog_api)
    user_id = (await catalog_api.client.get("/api/v1/me", headers=headers)).json()["id"]
    new_meals = catalog_api.app.state.configuration.values[ConfigKey.LIMITS].daily.new_meals  # none saved
    await rate_limit.retry_after(
        catalog_api.app.state.redis, f"food_day:{user_id}", new_meals, rate_limit.DAY_S, new_meals
    )

    response = await catalog_api.client.post(
        MEALS, json=meal_upload(phone_food_entry()), headers=headers | ik()
    )

    assert_error(response, 429, "rate_limited")
    assert int(response.headers["Retry-After"]) > 0
    assert phone_outcome(429, "rate_limited") == documented_outcome("rate_limited")


async def test_the_server_refuses_a_time_without_an_offset(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)

    response = await catalog_api.client.post(
        MEALS, json=meal_upload(phone_food_entry(), offset=""), headers=headers | ik()
    )

    fields = assert_error(response, 422, "validation_failed")["fields"]
    assert fields == {"logged_at": {"key": "errors.field_invalid", "params": {}}}


async def test_water_round_trips_as_the_phone_keeps_it(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    glass_ml = json.loads((ASSETS / "foods.json").read_text())["household_units"]["glass_ml"]
    phone_water = {DAY: 5, "2026-12-04": 0}  # LogService.water: date → glasses (0 after an Undo)

    saved = [
        await catalog_api.client.put(
            f"/api/v1/nutrition/water/{day}", json={"glass_ml": glass_ml, "glasses": glasses}, headers=headers
        )
        for day, glasses in phone_water.items()
    ]
    days = {"from": DAY, "to": "2026-12-04"}
    stored = (await catalog_api.client.get("/api/v1/nutrition/water", params=days, headers=headers)).json()

    assert {response.status_code for response in saved} == {200}
    assert {row["day"]: row["glasses"] for row in stored} == phone_water
    assert saved[0].json()["water_ml"] == 5 * glass_ml  # progress.json nutrition water


# --- weight and measurements (API.md §11) ---


async def post_measurement(api: Api, headers: dict[str, str], body: dict[str, Any]) -> Response:
    return await api.client.post("/api/v1/measurements", json=body, headers=headers | ik())


async def test_weight_and_tape_of_one_day_round_trip(api: Api) -> None:
    """The phone keeps weight (`WeightEntry {date, kg}`) and tape (`{date, chest_cm, …}`) apart; the server
    keeps one row per day and changes only the fields sent."""
    headers = await signed_in(api)
    weight = DEMO["progress"]["weight_log"][-1]
    tape = DEMO["progress"]["measurements"][-1]

    first = await post_measurement(api, headers, {"measured_on": weight["date"], "weight_kg": weight["kg"]})
    second = await post_measurement(api, headers, {"measured_on": tape["date"]} | without(tape, "date"))
    page = (await api.client.get("/api/v1/measurements", headers=headers)).json()

    assert (first.status_code, second.status_code) == (201, 200)
    assert len(page["items"]) == 1
    row = page["items"][0]
    assert row["weight_kg"] == weight["kg"]
    assert {key: row[key] for key in tape if key != "date"} == without(tape, "date")


async def test_a_replayed_measurement_answers_as_the_first_did(api: Api) -> None:
    headers = await signed_in(api) | ik()
    body = {"measured_on": DAY, "weight_kg": 75.4}

    sent = [await api.client.post("/api/v1/measurements", json=body, headers=headers) for _ in range(2)]
    page = (await api.client.get("/api/v1/measurements", headers=headers)).json()

    assert [response.status_code for response in sent] == [201, 201]
    assert sent[0].json() == sent[1].json()
    assert len(page["items"]) == 1


async def test_undoing_one_kind_keeps_the_other(api: Api) -> None:
    """Undo of a day's first weight (LogService.removeWeight) must send `weight_kg: null`, not DELETE, which
    removes that day's tape measurements too."""
    headers = await signed_in(api)
    await post_measurement(api, headers, {"measured_on": DAY, "weight_kg": 75.4, "waist_cm": 81.5})

    cleared = (await post_measurement(api, headers, {"measured_on": DAY, "weight_kg": None})).json()
    deleted = [await api.client.delete(f"/api/v1/measurements/{DAY}", headers=headers) for _ in range(2)]

    assert (cleared["weight_kg"], cleared["waist_cm"]) == (None, 81.5)
    assert [response.status_code for response in deleted] == [204, 204]


# --- progress photos and the avatar (API.md §5, §11) ---

PHOTO_START = "/api/v1/progress-photos/uploads"


async def upload_photo(
    api: Api, headers: dict[str, str], path: str, request: dict[str, Any]
) -> dict[str, Any]:
    """The phone's steps: start, PUT with exactly `upload_headers`, complete, poll until ready or rejected."""
    data = image_bytes()
    started = await api.client.post(path, json=request | {"size": len(data)}, headers=headers)
    assert started.status_code == 201, started.text
    upload = started.json()
    signed = {"Content-Type": request["content_type"], "Content-Length": str(len(data))}
    assert upload["upload_headers"] == signed
    await api.storage.write(f"staging/{upload['id']}", data, signed["Content-Type"])

    completed = await api.client.post(f"/api/v1/uploads/{upload['id']}/complete", headers=headers)
    assert (completed.status_code, completed.json()["status"]) == (202, "pending")
    await run_check(api, upload["id"])
    polled: dict[str, Any] = (await api.client.get(f"/api/v1/uploads/{upload['id']}", headers=headers)).json()
    return polled


async def test_a_progress_photo_upload_as_the_phone_will_do_it(api: Api) -> None:
    headers = await signed_in(api)

    photo_id = str(uuid.uuid4())
    request = {"client_uuid": photo_id, "taken_on": DAY, "content_type": "image/jpeg"}

    upload = await upload_photo(api, headers, PHOTO_START, request)
    photos = (await api.client.get("/api/v1/progress-photos", headers=headers)).json()["items"]

    assert (upload["status"], upload["reason"], upload["upload_url"]) == ("ready", None, None)
    [photo] = photos
    assert (photo["client_uuid"], photo["taken_on"]) == (photo_id, DAY)
    assert photo["id"] == upload["result"]["photo_id"]


async def test_an_avatar_upload_shows_in_the_profile(api: Api) -> None:
    headers = await signed_in(api)

    upload = await upload_photo(api, headers, "/api/v1/me/avatar/uploads", {"content_type": "image/png"})
    profile = (await api.client.get("/api/v1/me", headers=headers)).json()["profile"]

    assert upload["status"] == "ready"
    assert profile["avatar_url"]


async def test_a_repeated_photo_delete_is_204(api: Api) -> None:
    headers = await signed_in(api)
    photo_id = str(uuid.uuid4())
    request = {"client_uuid": photo_id, "taken_on": DAY, "content_type": "image/jpeg"}
    await upload_photo(api, headers, PHOTO_START, request)
    path = f"/api/v1/progress-photos/{photo_id}"

    deleted = [await api.client.delete(path, headers=headers) for _ in range(2)]

    assert [response.status_code for response in deleted] == [204, 204]


# --- progress, records, recovery (API.md §11, §12; progress.json). The numbers' parity with the phone is in
# tests/integration/test_progress.py (the demo history at progress.json as_of). ---


def test_record_and_recovery_ids_match_the_phone() -> None:
    rules = json.loads((ASSETS / "progress.json").read_text())
    phone_statuses = re.search(r"enum RecStatus \{([^}]*)\}", PROGRESS_MATH)
    assert phone_statuses
    # recStatusId: noData → no_data, the others by name.
    ids = {re.sub(r"([A-Z])", r"_\1", name.strip()).lower() for name in phone_statuses.group(1).split(",")}

    assert ids == set(get_args(RecoveryStatus)) == set(rules["recovery"]["status_rules"]["order"])
    assert set(get_args(RecordType)) == set(rules["strength"]["personal_records"]["types"])


async def test_a_record_keeps_the_local_day_of_its_workout(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    done = {"client_uuid": str(uuid.uuid4()), "kg": 60.0, "reps": 5, "done": True, "method": "manual"}
    workout = {
        "id": "w_early",
        "client_uuid": str(uuid.uuid4()),
        "routine_id": None,
        "name": "Early push",
        "started_at": "2026-12-02T01:00:00+05:30",
        "duration_s": 1800,
        "notes": None,
        "exercises": [{"exercise_id": "flat_bench_press", "sets": [done]}],
    }
    assert (await put_workout(catalog_api.client, headers, workout)).status_code == 201
    user_id = uuid.UUID((await catalog_api.client.get("/api/v1/me", headers=headers)).json()["id"])
    async with catalog_api.db() as session:  # the worker's job after a workout write
        await refresh_records(session, user_id, catalog_api.app.state.progress_rules.valid_reps)
        await session.commit()

    records = (await catalog_api.client.get("/api/v1/progress/records", headers=headers)).json()

    assert {record["achieved_at"][:10] for record in records} == {"2026-12-02"}


async def test_longer_progress_is_premium_required_on_the_free_plan(api: Api) -> None:
    await plan_limits_on(api)
    headers = await signed_in(api)

    today = date.today().isoformat()  # the phone sends its local day, within a day of the server's

    year = await api.client.get("/api/v1/progress", params={"range": "year", "today": today}, headers=headers)
    month = await api.client.get(
        "/api/v1/progress", params={"range": "month", "today": today}, headers=headers
    )

    assert_error(year, 403, "premium_required")
    assert (month.status_code, month.json()["last_day"]) == (200, today)


async def test_a_today_out_of_range_is_422(api: Api) -> None:
    headers = await signed_in(api)

    response = await api.client.get("/api/v1/progress", params={"today": "0001-01-01"}, headers=headers)

    assert_error(response, 422, "validation_failed")


# --- statuses the phone relies on, on the phase 5 writes ---

PHONE_WRITES = [
    ("PUT", f"{ROUTINES}/r_1"),
    ("DELETE", f"{ROUTINES}/r_1"),
    ("PUT", "/api/v1/me/favorites/flat_bench_press"),
    ("DELETE", "/api/v1/me/favorites/flat_bench_press"),
    ("PUT", "/api/v1/me/goals"),
    ("PUT", "/api/v1/me/active-program"),
    ("POST", MEALS),
    ("PUT", f"{MEALS}/fl_1"),
    ("DELETE", f"{MEALS}/fl_1"),
    ("PUT", f"/api/v1/nutrition/water/{DAY}"),
    ("POST", "/api/v1/measurements"),
    ("DELETE", f"/api/v1/measurements/{DAY}"),
    ("POST", PHOTO_START),
    ("POST", "/api/v1/me/avatar/uploads"),
]


@pytest.mark.parametrize(("method", "path"), PHONE_WRITES, ids=[f"{m} {p}" for m, p in PHONE_WRITES])
async def test_signed_out_and_suspended_map_to_signed_out(api: Api, method: str, path: str) -> None:
    signed_out = await api.client.request(method, path, json={})
    headers = await signed_in(api, EMAIL)
    await suspend(api, EMAIL)
    suspended = await api.client.request(method, path, json={}, headers=headers | ik())

    assert_error(signed_out, 401, "unauthenticated")
    assert_error(suspended, 403, "account_suspended")


async def test_an_oversized_routine_is_413_and_a_bad_one_422(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    unknown = phone_routine(exercises=[routine_exercise("retired_exercise")])

    too_large = await catalog_api.client.put(
        f"{ROUTINES}/r_1", json=phone_routine(name="x" * 1_100_000), headers=headers
    )
    invalid = await catalog_api.client.put(f"{ROUTINES}/r_1", json=unknown, headers=headers)

    assert_error(too_large, 413, "payload_too_large")
    assert "exercises[0].exercise_id" in assert_error(invalid, 422, "validation_failed")["fields"]
