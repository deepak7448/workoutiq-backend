"""Progress, records and recovery against the phone (progress_math_test.dart, which copies
fitzone-design/tools/check_progress.py) for the demo history, as of demo.json progress.as_of."""

import json
import uuid
from datetime import date, datetime
from typing import Any

import pytest

from app.services.progress import refresh_records
from app.services.recovery import RecoveryService
from tests.conftest import Api
from tests.helpers import (
    bearer,
    error_code,
    plan_limits_on,
    premium_plan,
    put_workout,
    sign_up,
    signed_in,
)

pytestmark = pytest.mark.integration

DEMO = uuid.UUID("5d2f6a8e-0c1b-4e3a-9f7d-6b5c4a3d2e1f")
# demo.json progress.as_of: `?today=` must be within a day of the server's UTC day, so the server's day is set
# to then (the rest of the app keeps the real clock: tokens, rate limits).
DEMO_DAY = date(2026, 12, 3)


@pytest.fixture(autouse=True)
def server_day_is_the_demo_day(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.core.instants.utc_today", lambda: DEMO_DAY)


def demo_doc(api: Api) -> dict[str, Any]:
    doc: dict[str, Any] = json.loads((api.app.state.settings.seed_data_dir / "demo.json").read_text())
    return doc


def c1_body(workout: dict[str, Any]) -> dict[str, Any]:
    """A demo.json history entry as the phone's C1 sends it."""

    def with_ids(exercise: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            {"client_uuid": str(uuid.uuid5(DEMO, f"{workout['id']}:{exercise['exercise_id']}:{i}"))} | done
            for i, done in enumerate(exercise["sets"])
        ]

    return {
        "id": workout["id"],
        "client_uuid": str(uuid.uuid5(DEMO, workout["id"])),
        "routine_id": workout.get("routine_id"),
        "name": workout["name"],
        "started_at": workout["started_at"],
        "duration_s": workout["duration_s"],
        "exercises": [{"exercise_id": x["exercise_id"], "sets": with_ids(x)} for x in workout["exercises"]],
    }


async def demo_user(api: Api) -> tuple[uuid.UUID, dict[str, str]]:
    """A person with the demo history (C1 each), its records rebuilt, the demo program and custom routine."""
    signed = await sign_up(api, "asha@example.com")
    headers = bearer(signed["tokens"])
    user_id = uuid.UUID(signed["user"]["id"])
    doc = demo_doc(api)
    for workout in doc["history"]:
        assert (await put_workout(api.client, headers, c1_body(workout))).status_code == 201
    async with api.db() as session:
        await refresh_records(session, user_id, api.app.state.progress_rules.valid_reps)
        await session.commit()
    await api.client.put(
        "/api/v1/me/active-program", json={"program_id": doc["active_program_id"]}, headers=headers
    )
    for routine in doc["custom_routines"]:
        body = routine | {"days": [routine["scheduled_day"]]}
        response = await api.client.put(f"/api/v1/me/routines/{routine['id']}", json=body, headers=headers)
        assert response.status_code == 201
    for entry in doc["progress"]["weight_log"]:
        await api.client.post(
            "/api/v1/measurements",
            json={"measured_on": entry["date"], "weight_kg": entry["kg"]},
            headers=headers | {"Idempotency-Key": f"w-{entry['date']}"},
        )
    return user_id, headers


def premium(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.users.plan_of", premium_plan)


def half(value: float) -> float:
    """roundHalfUp(value, .5), as the phone shows an estimated 1RM."""
    return int(value * 2 + 0.5) / 2


async def test_recovery_matches_the_phone(catalog_api: Api) -> None:
    user_id, _ = await demo_user(catalog_api)
    as_of = datetime.fromisoformat(demo_doc(catalog_api)["progress"]["as_of"])

    async with catalog_api.db() as session:
        recovery = await RecoveryService(session, catalog_api.app.state.progress_rules).recovery(
            user_id, as_of
        )

    muscles = {m.muscle_id: m for m in recovery.muscles}
    not_ready = {
        key: (m.status, m.load_72h) for key, m in muscles.items() if m.status in ("fatigued", "recovering")
    }
    assert not_ready == {
        "erector_spinae": ("recovering", 3.0),
        "wrist_flexors": ("recovering", 1.5),
        "gluteus_maximus": ("fatigued", 7.5),
        "rectus_femoris": ("recovering", 3.0),
        "vastus_lateralis": ("fatigued", 6.0),
        "vastus_medialis": ("fatigued", 6.0),
        "vastus_intermedius": ("fatigued", 6.0),
        "biceps_femoris": ("recovering", 5.0),
        "semitendinosus": ("recovering", 5.0),
        "semimembranosus": ("recovering", 5.0),
        "adductors": ("recovering", 4.5),
        "gastrocnemius": ("recovering", 1.0),
    }
    # In muscle-group order, then by id (the catalogue keeps no order within a group).
    assert {m.muscle_id for m in recovery.muscles if m.status == "no_data"} == {
        "sternocleidomastoid",
        "pectoralis_minor",
        "wrist_extensors",
        "pronators",
        "supinator",
        "transverse_abdominis",
        "gluteus_minimus",
        "tibialis_anterior",
    }
    assert recovery.suggestions == ["chest", "shoulders", "arms", "core"]
    assert recovery.estimate is True


async def test_recovery_of_a_new_person_is_all_no_data(catalog_api: Api) -> None:
    headers = bearer((await sign_up(catalog_api, "new@example.com"))["tokens"])

    body = (await catalog_api.client.get("/api/v1/recovery", headers=headers)).json()

    assert {m["status"] for m in body["muscles"]} == {"no_data"}
    assert body["suggestions"] == []
    assert body["estimate"] is True


async def test_records_match_the_phone(catalog_api: Api) -> None:
    _, headers = await demo_user(catalog_api)

    response = await catalog_api.client.get("/api/v1/progress/records", headers=headers)

    assert response.status_code == 200
    records = {(r["exercise_id"], r["record_type"]): r for r in response.json()}
    assert len({exercise for exercise, _ in records}) == 25
    squat = records["barbell_squat", "heaviest_set"]
    assert (squat["kg"], squat["reps"], squat["achieved_at"][:10]) == (92.5, 8, "2026-12-01")
    assert squat["achieved_at"].endswith("+05:30")  # the workout's local time, as the phone sent it
    expected_e1rm = {
        "barbell_squat": 117,
        "barbell_curl": 41,
        "leg_curl": 59.5,
        "romanian_deadlift": 110.5,
        "face_pull": 31.5,
    }
    for exercise, value in expected_e1rm.items():
        assert half(records[exercise, "best_e1rm"]["value"]) == value, exercise
    assert records["face_pull", "best_e1rm"]["achieved_at"][:10] == "2026-11-19"
    assert ("lateral_raise", "best_e1rm") not in records  # reps > 12 give no estimate
    assert records["pull_up", "most_reps_bodyweight"]["value"] == 9
    assert records["hanging_leg_raise", "most_reps_bodyweight"]["value"] == 10


async def test_progress_matches_the_phone(catalog_api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    _, headers = await demo_user(catalog_api)
    premium(monkeypatch)

    response = await catalog_api.client.get(
        "/api/v1/progress",
        params={"range": "year", "today": "2026-12-03", "strength": "true"},
        headers=headers,
    )

    assert response.status_code == 200
    body = response.json()
    weeks = [(w["week_start"], w["workouts"], w["sets"], w["volume_kg"], w["minutes"]) for w in body["weeks"]]
    assert weeks == [
        ("2026-10-05", 4, 82, 28874.0, 242),
        ("2026-10-12", 3, 63, 22434.0, 183),
        ("2026-10-19", 4, 82, 31620.0, 241),
        ("2026-10-26", 3, 59, 27103.0, 180),
        ("2026-11-02", 4, 82, 34366.0, 240),
        ("2026-11-09", 2, 40, 18738.0, 122),
        ("2026-11-16", 3, 63, 28640.0, 185),
        ("2026-11-23", 3, 65, 23383.5, 187),
        ("2026-11-30", 1, 11, 9695.0, 41),
    ]
    assert body["weeks"][-1]["current"] is True
    assert body["consistency"] == {"consistent_weeks": 3, "finished_weeks": 8}
    assert (body["weight_trend"]["change_kg"], body["weight_trend"]["change_since"]) == (0.7, "2026-11-05")
    squat = next(s for s in body["strength"] if s["exercise_id"] == "barbell_squat")
    assert half(max(point["e1rm"] for point in squat["e1rm_series"])) == 117
    assert body["estimate"] is True


async def test_the_free_plan_sees_four_weeks_without_strength(catalog_api: Api) -> None:
    await plan_limits_on(catalog_api)
    _, headers = await demo_user(catalog_api)
    url = "/api/v1/progress"

    month = await catalog_api.client.get(url, params={"today": "2026-12-03"}, headers=headers)
    year = await catalog_api.client.get(url, params={"range": "year"}, headers=headers)
    strength = await catalog_api.client.get(url, params={"strength": "true"}, headers=headers)

    assert [w["week_start"] for w in month.json()["weeks"]] == [
        "2026-11-09",
        "2026-11-16",
        "2026-11-23",
        "2026-11-30",
    ]
    assert month.json()["strength"] is None
    assert (year.status_code, error_code(year)) == (403, "premium_required")
    assert (strength.status_code, error_code(strength)) == (403, "premium_required")


async def test_the_free_progress_ranges_are_an_admin_setting(catalog_api: Api) -> None:
    await plan_limits_on(catalog_api, free_progress_ranges=["week"])
    _, headers = await demo_user(catalog_api)
    url = "/api/v1/progress"

    week = await catalog_api.client.get(url, params={"range": "week"}, headers=headers)
    month = await catalog_api.client.get(url, params={"range": "month"}, headers=headers)

    assert week.status_code == 200
    assert (month.status_code, error_code(month)) == (403, "premium_required")


async def test_without_plan_limits_everyone_reads_every_range(catalog_api: Api) -> None:
    _, headers = await demo_user(catalog_api)

    year = await catalog_api.client.get(
        "/api/v1/progress", params={"range": "year", "strength": "true"}, headers=headers
    )

    assert year.status_code == 200
    assert year.json()["range"] == "year"
    assert year.json()["strength"] is not None


async def test_another_persons_history_is_not_counted(catalog_api: Api) -> None:
    await demo_user(catalog_api)
    other = bearer((await sign_up(catalog_api, "ravi@example.com"))["tokens"])

    progress = (await catalog_api.client.get("/api/v1/progress", headers=other)).json()
    records = (await catalog_api.client.get("/api/v1/progress/records", headers=other)).json()

    assert progress["weeks"] == []
    assert progress["weight_trend"]["entries"] == []
    assert records == []


@pytest.mark.parametrize(
    ("today", "status"),
    [("2026-12-01", 422), ("2026-12-02", 200), ("2026-12-04", 200), ("2026-12-05", 422), ("9999-12-31", 422)],
)
async def test_today_must_be_within_a_day_of_the_server(catalog_api: Api, today: str, status: int) -> None:
    """Closes the D-19 bypass (a far `today` reads old weeks as "the last 4") and the overflow 500."""
    headers = bearer((await sign_up(catalog_api, "ravi@example.com"))["tokens"])

    response = await catalog_api.client.get("/api/v1/progress", params={"today": today}, headers=headers)

    assert response.status_code == status
    if status == 422:
        assert response.json()["error"]["fields"] == {"today": {"key": "errors.field_invalid", "params": {}}}


async def test_free_people_keep_their_whole_record_and_weight_history(catalog_api: Api) -> None:
    """DECISIONS D-19: only `/progress` analytics are limited; records and measurements are not."""
    _, headers = await demo_user(catalog_api)

    records = await catalog_api.client.get("/api/v1/progress/records", headers=headers)
    weights = await catalog_api.client.get("/api/v1/measurements", params={"limit": 200}, headers=headers)

    assert records.status_code == 200
    assert len(records.json()) > 0
    weight_log = demo_doc(catalog_api)["progress"]["weight_log"]
    assert len(weights.json()["items"]) == len(weight_log)


async def test_a_replayed_weight_returns_its_status_without_writing(api: Api) -> None:
    """k1 saves 80, k2 saves 81 for the same day; k1 again must not put 80 back."""
    headers = await signed_in(api)
    url = "/api/v1/measurements"

    async def send(key: str, kg: float) -> Any:
        body = {"measured_on": "2026-12-03", "weight_kg": kg}
        return await api.client.post(url, json=body, headers=headers | {"Idempotency-Key": key})

    first, second, replay = await send("k1", 80), await send("k2", 81), await send("k1", 80)
    stored = (await api.client.get(url, headers=headers)).json()

    assert (first.status_code, second.status_code, replay.status_code) == (201, 200, 201)
    assert replay.json()["weight_kg"] == 81
    assert [m["weight_kg"] for m in stored["items"]] == [81]
