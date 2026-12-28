"""The phone's account sync against the server (API.md §4, §7 to §11): every request it sends is accepted, a
repeat changes nothing, and what the account then answers holds what the phone sent, in a form its code can
read."""

import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from tests.conftest import Api
from tests.contract.phone_sync import (
    BODIES,
    FILE,
    READS,
    REMOVALS,
    SAVES,
    SWITCH,
    WORKOUT,
    call,
    read,
    rows,
    save_all,
)
from tests.contract.test_error_bodies import assert_error
from tests.contract.test_phone_models import problems
from tests.helpers import plan_limits_on, read_back, signed_in

pytestmark = pytest.mark.contract

INDIA = timezone(timedelta(hours=5, minutes=30))  # the phone of the fixture
WORKOUT_BODY = BODIES[f"PUT /v1/workouts/{WORKOUT}"]
ROUTINE = "PUT /v1/me/routines/r_1"
MEAL = "PUT /v1/nutrition/meals/fl_1"
MEASUREMENT = "POST /v1/measurements"
IMPORTED = "PUT /v1/imported-workouts/health_connect/hc_1"
CONNECTION = "PUT /v1/health-connections/health_connect"
ACTIVITY = "POST /v1/activity/sync"
HEART_RATE = f"PUT /v1/heart-rate/workout/{WORKOUT}"
# The phone sends its own exercises and foods before anything that names them (API.md §7a, §10a).
OWN_ITEMS = [
    (route, body) for route, body in SAVES if route.startswith(("PUT /v1/me/exercises/", "PUT /v1/me/foods/"))
]


async def with_own_items(api: Api) -> dict[str, str]:
    """Signed in, with the fixture's own exercise and food saved, as the phone has them before a workout."""
    headers = await signed_in(api)
    for route, body in OWN_ITEMS:
        assert (await call(api.client, headers, route, body)).status_code in (200, 201)
    return headers


async def account(api: Api, headers: dict[str, str]) -> dict[str, Any]:
    return {kind: await read(api.client, headers, kind) for kind in READS}


def without_write_times(node: Any) -> Any:
    """`updated_at` and `last_sync_at` say when something was last sent, so a repeat moves them."""
    if isinstance(node, dict):
        return {
            key: without_write_times(value)
            for key, value in node.items()
            if key not in ("updated_at", "last_sync_at")
        }
    return [without_write_times(item) for item in node] if isinstance(node, list) else node


# --- sending ---


async def test_every_request_is_accepted_and_a_repeat_changes_nothing(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)

    first = await save_all(catalog_api.client, headers)
    before = await account(catalog_api, headers)
    again = await save_all(catalog_api.client, headers)

    assert without_write_times(await account(catalog_api, headers)) == without_write_times(before)
    assert {answer.status_code for answer in again.values()} == {200, 204}  # nothing new: no 201
    sent = len(BODIES[ACTIVITY]["days"]) + len(BODIES[ACTIVITY]["sessions"])
    assert first[ACTIVITY].json() == {"accepted": sent, "unchanged": 0, "deleted": 0, "rejected": []}
    assert again[ACTIVITY].json() == {"accepted": 0, "unchanged": sent, "deleted": 0, "rejected": []}


@pytest.mark.parametrize("route", [route for route in BODIES if "workouts/0" in route or "routines" in route])
async def test_the_same_id_with_another_body_is_an_edit(catalog_api: Api, route: str) -> None:
    headers = await with_own_items(catalog_api)

    created = await call(catalog_api.client, headers, route, BODIES[route])
    edited = await call(catalog_api.client, headers, route, BODIES[route] | {"name": "Renamed"})

    assert (created.status_code, edited.status_code) == (201, 200)
    assert (edited.json()["id"], edited.json()["name"]) == (created.json()["id"], "Renamed")


async def test_the_phone_sends_only_activity_types_the_server_takes(api: Api) -> None:
    """wearables.json also has `activity_sessions_read` and `resting_heart_rate_read`, which the server
    refuses: the phone sends the first as `workouts_read` and leaves the second out."""
    headers = await signed_in(api)
    await call(api.client, headers, SWITCH, {"activity_to_account": True})

    sent = await call(api.client, headers, CONNECTION, BODIES[CONNECTION])
    by_phone_name = await call(
        api.client,
        headers,
        CONNECTION,
        {"granted_types": ["activity_sessions_read", "resting_heart_rate_read"]},
    )

    assert sent.status_code == 200, sent.text
    assert "workouts_read" in sent.json()["granted_types"]
    assert set(assert_error(by_phone_name, 422, "validation_failed")["fields"]) == {
        "granted_types[0]",
        "granted_types[1]",
    }


# --- reading it back, as SyncKind.read does ---


async def test_workouts_come_back_as_they_were_sent(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    await save_all(catalog_api.client, headers)

    found = {row["client_uuid"]: row for row in rows(await read(catalog_api.client, headers, "workouts"))}

    sent = {
        body["client_uuid"]: body for route, body in BODIES.items() if route.startswith("PUT /v1/workouts")
    }
    assert found.keys() == sent.keys()
    for client_uuid, row in found.items():
        phone_row = row | {"id": row["local_id"]}
        body = sent[client_uuid]
        assert {key: phone_row[key] for key in body} == body | {"exercises": read_back(body["exercises"])}
        assert problems("person.dart", "LoggedWorkout", phone_row) == set()
        for exercise in row["exercises"]:
            assert problems("person.dart", "LoggedExercise", exercise) == set()
            assert (
                set().union(*(problems("person.dart", "LoggedSet", done) for done in exercise["sets"]))
                == set()
            )
    summary = found[WORKOUT]["heart_rate"]
    assert {key: summary[key] for key in BODIES[HEART_RATE]} == BODIES[HEART_RATE]
    assert problems("person.dart", "HeartRateSummary", summary) == set()


async def test_routines_favourites_and_goals_come_back(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    await save_all(catalog_api.client, headers)

    found = {row["id"]: row for row in rows(await read(catalog_api.client, headers, "routines"))}
    favourites = rows(await read(catalog_api.client, headers, "favourites"))
    (goal,) = rows(await read(catalog_api.client, headers, "goals"))

    sent = {
        route.split("/")[-1]: body
        for route, body in BODIES.items()
        if route.startswith("PUT /v1/me/routines/")
    }
    assert found.keys() == sent.keys()  # r_1, and r_pair with a superset
    for routine_id, routine in found.items():
        body = sent[routine_id]
        assert {key: routine[key] for key in body} == body | {"exercises": read_back(body["exercises"])}
        assert problems("program.dart", "Routine", routine) == set()
        for exercise in routine["exercises"]:
            assert problems("program.dart", "RoutineExercise", exercise) == set()
    assert favourites == ["flat_bench_press"]
    assert {key: goal[key] for key in ("metric", "period", "target", "active")} == {
        **BODIES["POST /v1/activity/goals"],
        "active": True,
    }
    assert type(goal["target"]) is int  # the phone casts it with `as int`


async def test_food_water_and_body_come_back(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    await save_all(catalog_api.client, headers)

    meals = rows(await read(catalog_api.client, headers, "food"))
    (meal,) = [row for row in meals if row["client_id"] == "fl_1"]  # fl_2 is of the person's own food
    (water,) = rows(await read(catalog_api.client, headers, "water"))
    body = rows(await read(catalog_api.client, headers, "body"))

    sent = BODIES[MEAL]
    assert {key: meal[key] for key in sent if key != "logged_at"} == {
        key: value for key, value in sent.items() if key != "logged_at"
    }
    assert problems("person.dart", "FoodLogEntry", meal | {"id": meal["client_id"]}) == set()
    assert (water["day"], water["glasses"], water["glass_ml"]) == ("2026-12-02", 7, 250)
    assert type(water["glasses"]) is type(water["glass_ml"]) is int
    sent_days = [day for route, day in SAVES if route == MEASUREMENT]  # newest first, like the answer
    assert [{key: row[key] for key in BODIES[MEASUREMENT]} for row in body] == sent_days


async def test_switches_imports_and_activity_come_back(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    await save_all(catalog_api.client, headers)

    settings = (await read(catalog_api.client, headers, "switches"))["settings"]
    imports = rows(await read(catalog_api.client, headers, "imports"))
    (connection,) = rows(await read(catalog_api.client, headers, "connections"))
    days = (await read(catalog_api.client, headers, "activity_days"))["days"]
    (session,) = rows(await read(catalog_api.client, headers, "activity_sessions"))

    assert (settings["hr_to_account"], settings["activity_to_account"]) == (True, True)
    found = {f"{row['source_platform']}/{row['source_record_id']}": row for row in imports}
    sent = {
        route.removeprefix("PUT /v1/imported-workouts/"): body
        for route, body in SAVES
        if "imported-workouts" in route
    }
    assert found.keys() == sent.keys()
    for record, row in found.items():
        assert {key: row[key] for key in sent[record]} == sent[record]
        phone_row = row | {
            "id": row["source_record_id"],
            "platform": row["source_platform"],
            "choice": row["duplicate_choice"],
        }
        assert problems("wearables.dart", "ImportedWorkout", phone_row) == set()
        assert problems("person.dart", "HeartRateSummary", row["heart_rate"]) == set()
    assert connection["platform"] == BODIES[ACTIVITY]["platform"]
    by_day = {day["day"]: day for day in days}
    read_day = by_day["2026-12-04"]
    assert (read_day["steps"], read_day["distance_m"], read_day["active_energy_kcal"]) == (5000, 3200, 180)
    assert by_day["2026-12-05"]["steps"] is None  # no data is null, never 0
    (sent_session,) = BODIES[ACTIVITY]["sessions"]
    assert {key: session[key] for key in sent_session} == sent_session
    assert type(session["duration_s"]) is int


# --- times: what Dart's DateTime.parse reads, and whose clock they are on ---

DART_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)")


def times(node: Any) -> list[str]:
    if isinstance(node, list):
        return [found for item in node for found in times(item)]
    if not isinstance(node, dict):
        return []
    here = [value for key, value in node.items() if key.endswith("_at") and value is not None]
    return here + [found for value in node.values() for found in times(value)]


async def test_every_time_in_the_account_has_an_offset(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    await save_all(catalog_api.client, headers)

    found = times(await account(catalog_api, headers))

    assert len(found) > 10
    assert [time for time in found if not DART_TIME.fullmatch(time)] == []


@pytest.mark.parametrize("offset", ["+05:30", "-03:30", "+14:00", "+00:00"])
async def test_starts_keep_the_phones_own_clock(catalog_api: Api, offset: str) -> None:
    """The phone reads the local day of a workout from the text (`startedAt.substring(0, 10)`), so a start
    must come back on the clock it was sent with, never turned into UTC."""
    headers = await with_own_items(catalog_api)
    client, start = catalog_api.client, f"2026-12-03T00:30:00{offset}"
    activity = BODIES[ACTIVITY]
    await call(client, headers, SWITCH, {"activity_to_account": True})
    await call(client, headers, CONNECTION, BODIES[CONNECTION])

    await call(client, headers, ROUTINE, BODIES[ROUTINE] | {"created_at": start})
    await call(client, headers, f"PUT /v1/workouts/{WORKOUT}", WORKOUT_BODY | {"started_at": start})
    await call(client, headers, IMPORTED, BODIES[IMPORTED] | {"started_at": start})
    sessions = [activity["sessions"][0] | {"started_at": start}]
    await call(client, headers, ACTIVITY, activity | {"sessions": sessions})

    back = start.replace("+00:00", "Z")
    assert rows(await read(client, headers, "routines"))[0]["created_at"] == back
    for kind in ("workouts", "imports", "activity_sessions"):
        assert rows(await read(client, headers, kind))[0]["started_at"] == back, kind


async def test_food_logged_after_midnight_stays_on_its_day(catalog_api: Api) -> None:
    """`logged_at` comes back in UTC, here the day before; the phone takes the day from `eaten_on` and only
    the time of day from `logged_at`, on its own clock."""
    headers = await signed_in(catalog_api)
    late = {"eaten_on": "2026-12-02", "logged_at": "2026-12-02T00:30:00+05:30"}
    await call(catalog_api.client, headers, MEAL, BODIES[MEAL] | late)

    meals = rows(await read(catalog_api.client, headers, "food"))
    (meal,) = [row for row in meals if row["client_id"] == "fl_1"]  # fl_2 is of the person's own food

    assert (meal["eaten_on"], meal["logged_at"]) == ("2026-12-02", "2026-12-01T19:00:00Z")
    on_the_phone = datetime.fromisoformat(meal["logged_at"]).astimezone(INDIA)
    assert f"{meal['eaten_on']}T{on_the_phone:%H:%M:%S}" == "2026-12-02T00:30:00"


async def test_updated_at_moves_with_every_write(catalog_api: Api) -> None:
    """The phone compares it with its own change to decide which copy is newer."""
    headers = await signed_in(catalog_api)
    kinds = ("routines", "food", "water", "body")

    moments = []
    for _ in range(2):
        await save_all(catalog_api.client, headers)
        answers = {kind: rows(await read(catalog_api.client, headers, kind))[0] for kind in kinds}
        moments.append({kind: datetime.fromisoformat(row["updated_at"]) for kind, row in answers.items()})

    assert all(moments[0][kind] < moments[1][kind] for kind in kinds)
    assert {moment.utcoffset() for moment in moments[0].values()} == {timedelta(0)}


# --- what is empty ---


async def test_what_the_phone_leaves_empty_comes_back_null(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    client = catalog_api.client
    await save_all(client, headers)
    measurement = dict.fromkeys(BODIES[MEASUREMENT]) | {"measured_on": "2026-12-02", "waist_cm": 80.5}
    (walk,) = BODIES[ACTIVITY]["sessions"]
    bare_walk = walk | {"distance_m": None, "active_energy_kcal": None, "source_app": None}

    await call(client, headers, MEASUREMENT, measurement)
    await call(client, headers, MEAL, BODIES[MEAL] | {"logged_at": None})
    await call(client, headers, IMPORTED, BODIES[IMPORTED] | {"recorded_by": None, "note": None})
    await call(client, headers, ACTIVITY, BODIES[ACTIVITY] | {"days": [], "sessions": [bare_walk]})

    body = rows(await read(client, headers, "body"))[0]
    assert (body["weight_kg"], body["waist_cm"]) == (None, 80.5)  # an explicit null clears the weight
    (meal,) = [row for row in rows(await read(client, headers, "food")) if row["client_id"] == "fl_1"]
    assert meal["logged_at"] is None
    imported = rows(await read(client, headers, "imports"))[0]
    assert (imported["recorded_by"], imported["note"], imported["duplicate_choice"]) == (None, None, None)
    (session,) = rows(await read(client, headers, "activity_sessions"))
    assert (session["distance_m"], session["active_energy_kcal"], session["source_app"]) == (None, None, None)


async def test_a_day_the_health_app_emptied_is_deleted(api: Api) -> None:
    headers = await signed_in(api)
    await call(api.client, headers, SWITCH, {"activity_to_account": True})
    for route in (CONNECTION, ACTIVITY):
        await call(api.client, headers, route, BODIES[route])
    emptied = [day | {"value": None} for day in BODIES[ACTIVITY]["days"]]

    answer = await call(api.client, headers, ACTIVITY, BODIES[ACTIVITY] | {"days": emptied, "sessions": []})

    assert (answer.status_code, answer.json()["deleted"]) == (200, len(emptied))
    days = (await read(api.client, headers, "activity_days"))["days"]
    assert all(day["steps"] is day["distance_m"] is day["active_energy_kcal"] is None for day in days)


# --- deleting ---


async def test_the_phone_removes_everything_and_a_repeat_changes_nothing(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    client = catalog_api.client
    await save_all(client, headers)
    (connection,) = rows(await read(client, headers, "connections"))

    for route, body in REMOVALS:
        sent_to = route.replace("uuid-health_connect", connection["id"])  # the id of the phone's fake server
        answers = [await call(client, headers, sent_to, body) for _ in range(2)]
        assert {answer.status_code for answer in answers} == {204 if body is None else 200}, route

    left = await account(catalog_api, headers)
    empty = ("favourites", "food", "imports", "activity_sessions")
    assert {kind: rows(left[kind]) for kind in empty} == {kind: [] for kind in empty}
    # The phone's file saves r_pair but doesn't remove it (yet); whatever it removes is gone.
    saved = {route.split("/")[-1] for route in BODIES if route.startswith("PUT /v1/me/routines/")}
    removed = {route.split("/")[-1] for route, _ in REMOVALS if route.startswith("DELETE /v1/me/routines/")}
    assert {row["id"] for row in rows(left["routines"])} == saved - removed
    (workout,) = rows(left["workouts"])
    assert (workout["client_uuid"], workout["heart_rate"]) == (WORKOUT, None)
    (body_row,) = rows(left["body"])  # the weight is gone, the tape of that day stays
    assert (body_row["measured_on"], body_row["weight_kg"], body_row["waist_cm"]) == (
        "2026-12-02",
        None,
        80.5,
    )
    assert rows(left["connections"])[0]["status"] == "disconnected"
    assert all(day["steps"] is None for day in left["activity_days"]["days"])


async def test_removing_an_imports_heart_rate_keeps_the_import(catalog_api: Api) -> None:
    """Sent when the health app no longer has the heart rate; the phone's file has no such request."""
    headers = await signed_in(catalog_api)
    await save_all(catalog_api.client, headers)
    route = "DELETE /v1/heart-rate/imported/health_connect%3Ahc_1"

    answers = [await call(catalog_api.client, headers, route) for _ in range(2)]

    assert [answer.status_code for answer in answers] == [204, 204]
    imports = rows(await read(catalog_api.client, headers, "imports"))
    assert {row["source_record_id"]: row["heart_rate"] is None for row in imports} == {
        "hc_1": True,
        "left_on": False,
    }


async def test_a_workout_sent_again_after_its_delete_is_stored(catalog_api: Api) -> None:
    """The phone's PUT and DELETE of a workout carry the same Idempotency-Key (its UUID): the second PUT must
    not be taken for a replay of the first."""
    headers = await with_own_items(catalog_api)
    route = f"PUT /v1/workouts/{WORKOUT}"

    await call(catalog_api.client, headers, route, WORKOUT_BODY)
    await call(catalog_api.client, headers, f"DELETE /v1/workouts/{WORKOUT}")
    again = await call(catalog_api.client, headers, route, WORKOUT_BODY)

    assert again.status_code == 201, again.text
    assert len(rows(await read(catalog_api.client, headers, "workouts"))) == 1


async def test_switches_off_delete_the_copies_and_refuse_more(catalog_api: Api) -> None:
    """The phone sends no delete of its own, and turns its switch off when it reads one of these two codes."""
    headers = await signed_in(catalog_api)
    client = catalog_api.client
    await save_all(client, headers)

    for switch in ("hr_to_account", "activity_to_account"):
        assert (await call(client, headers, SWITCH, {switch: False})).status_code == 200

    assert_error(await call(client, headers, HEART_RATE, BODIES[HEART_RATE]), 422, "hr_sync_off")
    for route in (CONNECTION, ACTIVITY):
        assert_error(await call(client, headers, route, BODIES[route]), 422, "activity_sync_off")
    left = await account(catalog_api, headers)
    assert [row["heart_rate"] for row in rows(left["workouts"]) + rows(left["imports"])] == [None] * 4
    assert rows(left["connections"]) == rows(left["activity_sessions"]) == []
    assert len(rows(left["goals"])) == 1  # goals need no switch


# --- refusals the phone tells apart (SyncService._why reads the code and the field paths) ---


@pytest.mark.parametrize(
    ("route", "changes", "field"),
    [
        (f"PUT /v1/workouts/{WORKOUT}", {"name": "n" * 81}, "name"),
        (f"PUT /v1/workouts/{WORKOUT}", {"notes": "n" * 2001}, "notes"),
        (ROUTINE, {"name": "n" * 81}, "name"),
        (IMPORTED, {"note": "n" * 501}, "note"),
        (
            f"PUT /v1/workouts/{WORKOUT}",
            {"exercises": [{"exercise_id": "from_a_newer_app", "sets": []}]},
            "exercises[0].exercise_id",
        ),
        (
            ROUTINE,
            {"exercises": [BODIES[ROUTINE]["exercises"][0] | {"exercise_id": "from_a_newer_app"}]},
            "exercises[0].exercise_id",
        ),
    ],
)
async def test_a_refusal_names_the_field_the_phone_looks_for(
    catalog_api: Api, route: str, changes: dict[str, Any], field: str
) -> None:
    headers = await signed_in(catalog_api)

    refused = await call(catalog_api.client, headers, route, BODIES[route] | changes)

    assert list(assert_error(refused, 422, "validation_failed")["fields"]) == [field]


async def test_an_unknown_favourite_names_its_exercise(catalog_api: Api) -> None:
    refused = await call(
        catalog_api.client, await signed_in(catalog_api), "PUT /v1/me/favorites/from_a_newer_app"
    )

    assert list(assert_error(refused, 422, "validation_failed")["fields"]) == ["exercise_id"]


async def test_one_routine_too_many_leaves_the_others_alone(catalog_api: Api) -> None:
    """The free plan keeps 3. The 4th stays on the phone until there is room or a plan; the rest goes on."""
    await plan_limits_on(catalog_api)
    headers = await signed_in(catalog_api)
    client, body = catalog_api.client, BODIES[ROUTINE]
    for number in range(1, 4):
        assert (await call(client, headers, f"PUT /v1/me/routines/r_{number}", body)).status_code == 201

    fourth = await call(client, headers, "PUT /v1/me/routines/r_4", body)
    edit = await call(client, headers, ROUTINE, body | {"name": "Still editable"})
    await call(client, headers, "DELETE /v1/me/routines/r_2")
    now_it_fits = await call(client, headers, "PUT /v1/me/routines/r_4", body)

    assert_error(fourth, 403, "premium_required")
    assert (edit.status_code, now_it_fits.status_code) == (200, 201)


# --- paging ---


async def test_the_phone_reaches_every_record_page_by_page(catalog_api: Api) -> None:
    """One row a page, the cursor sent back as it came; no record twice, none missing."""
    headers = await with_own_items(catalog_api)
    client = catalog_api.client
    for number in range(1, 4):
        client_uuid = str(uuid.uuid4())
        day = f"2026-12-0{number}"
        for route, body in [
            (f"PUT /v1/workouts/{client_uuid}", WORKOUT_BODY | {"client_uuid": client_uuid}),
            (f"PUT /v1/nutrition/meals/fl_{number}", BODIES[MEAL]),
            (f"PUT /v1/nutrition/water/{day}", BODIES["PUT /v1/nutrition/water/2026-12-02"]),
            (MEASUREMENT, BODIES[MEASUREMENT] | {"measured_on": day}),
            (f"PUT /v1/imported-workouts/health_connect/hc_{number}", BODIES[IMPORTED]),
        ]:
            assert (await call(client, headers, route, body)).status_code in (200, 201)
    ids = {"workouts": "client_uuid", "food": "client_id", "water": "day", "body": "measured_on"}

    for kind, name in (ids | {"imports": "source_record_id"}).items():
        path = re.sub(r"limit=\d+", "limit=1", READS[kind])
        seen, cursor = [], ""
        while cursor is not None:
            response = await client.get(
                f"/api{path}" + (f"&cursor={cursor}" if cursor else ""), headers=headers
            )
            assert response.status_code == 200, response.text
            seen += [row[name] for row in response.json()["items"]]
            cursor = response.json()["next_cursor"]
        assert len(seen) == len(set(seen)) == 3, kind


# --- the copy ---

PHONE_FILE = FILE.parents[4] / "workoutiq-mobile" / "test" / "fixtures" / "sync" / "requests.json"


@pytest.mark.skipif(
    not PHONE_FILE.exists(), reason="the phone's new sync isn't merged into workoutiq-mobile yet"
)
def test_the_copy_is_the_phones_own_file() -> None:
    assert PHONE_FILE.read_text() == FILE.read_text(), "copy it again: tests/fixtures/phone_sync/README.md"
