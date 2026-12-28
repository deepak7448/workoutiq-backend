"""Custom routines, favourites, goals and the active program (API.md §5, §7; DECISIONS D-19)."""

from typing import Any

import pytest
from sqlalchemy import text

from tests.conftest import Api
from tests.helpers import error_code, plan_limits_on, premium_plan, signed_in

pytestmark = pytest.mark.integration
# The phone writes rep ranges with an en dash.
EN_DASH = "\N{EN DASH}"


def routine(**changes: Any) -> dict[str, Any]:
    return {
        "name": "My arm day",
        "focus": "Arms",
        "estimated_minutes": 30,
        "days": ["sat"],
        "created_at": "2026-11-28T10:15:00+05:30",
        "exercises": [
            {"exercise_id": "preacher_curl", "sets": 3, "reps": f"8{EN_DASH}12", "rest_s": 60, "kg": 25},
            {
                "exercise_id": "rope_pushdown",
                "sets": 3,
                "reps": f"10{EN_DASH}15",
                "rest_s": 60,
                "notes": "slow",
            },
        ],
    } | changes


async def put_routine(api: Api, headers: dict[str, str], client_id: str, **changes: Any) -> Any:
    return await api.client.put(f"/api/v1/me/routines/{client_id}", json=routine(**changes), headers=headers)


async def test_create_replace_list_and_delete(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)

    created = await put_routine(catalog_api, headers, "custom_my_arm_day")
    replaced = await put_routine(catalog_api, headers, "custom_my_arm_day", name="Arms", days=["sat", "mon"])
    listed = await catalog_api.client.get("/api/v1/me/routines", headers=headers)
    deleted = await catalog_api.client.delete("/api/v1/me/routines/custom_my_arm_day", headers=headers)
    deleted_again = await catalog_api.client.delete("/api/v1/me/routines/custom_my_arm_day", headers=headers)

    assert created.status_code == 201
    assert created.json()["exercises"][0] == {
        "exercise_id": "preacher_curl",
        "sets": 3,
        "reps": f"8{EN_DASH}12",
        "rest_s": 60,
        "notes": None,
        "kg": 25.0,
        "superset": None,  # missing in the upload (an older phone)
    }
    assert replaced.status_code == 200
    assert replaced.json()["days"] == ["mon", "sat"]  # week order
    assert [r["name"] for r in listed.json()] == ["Arms"]
    assert listed.json()[0]["created_at"] == "2026-11-28T10:15:00+05:30"  # as the phone sent it
    assert (deleted.status_code, deleted_again.status_code) == (204, 204)
    assert (await catalog_api.client.get("/api/v1/me/routines", headers=headers)).json() == []


async def test_a_superset_is_stored_and_read_back(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    exercises = routine()["exercises"]
    paired = [exercise | {"superset": 1} for exercise in exercises]

    saved = await put_routine(catalog_api, headers, "custom_pair", exercises=paired)
    listed = await catalog_api.client.get("/api/v1/me/routines", headers=headers)

    assert saved.status_code == 201
    assert [x["superset"] for x in saved.json()["exercises"]] == [1, 1]
    assert [x["superset"] for x in listed.json()[0]["exercises"]] == [1, 1]


@pytest.mark.parametrize("superset", [0, 51])
async def test_a_superset_out_of_range_is_refused(catalog_api: Api, superset: int) -> None:
    headers = await signed_in(catalog_api)
    exercises = routine()["exercises"]
    exercises[0]["superset"] = superset

    response = await put_routine(catalog_api, headers, "custom_bad", exercises=exercises)

    assert response.status_code == 422
    assert "exercises[0].superset" in response.json()["error"]["fields"]


async def test_the_free_plan_keeps_three_routines(catalog_api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    await plan_limits_on(catalog_api)
    headers = await signed_in(catalog_api)
    for n in range(3):
        assert (await put_routine(catalog_api, headers, f"r{n}")).status_code == 201

    fourth = await put_routine(catalog_api, headers, "r3")
    replace = await put_routine(catalog_api, headers, "r1", name="Still fine")
    monkeypatch.setattr("app.services.routines.plan_of", premium_plan)
    premium_fourth = await put_routine(catalog_api, headers, "r3")

    assert (fourth.status_code, error_code(fourth)) == (403, "premium_required")
    assert replace.status_code == 200
    assert premium_fourth.status_code == 201


async def test_the_free_routine_count_is_an_admin_setting(catalog_api: Api) -> None:
    await plan_limits_on(catalog_api, free_routines=1)
    headers = await signed_in(catalog_api)

    first = await put_routine(catalog_api, headers, "r0")
    second = await put_routine(catalog_api, headers, "r1")

    assert first.status_code == 201
    assert (second.status_code, error_code(second)) == (403, "premium_required")


async def test_without_plan_limits_only_the_cap_against_abuse_applies(
    catalog_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.services.routines.MAX_ROUTINES", 4)
    headers = await signed_in(catalog_api)

    created = [(await put_routine(catalog_api, headers, f"r{n}")).status_code for n in range(4)]
    fifth = await put_routine(catalog_api, headers, "r4")
    replace = await put_routine(catalog_api, headers, "r1", name="Still fine")
    kept = (await catalog_api.client.get("/api/v1/me/routines", headers=headers)).json()

    assert created == [201] * 4  # past `plans.free_routines`
    assert (fifth.status_code, error_code(fifth)) == (422, "validation_failed")
    assert fifth.json()["error"]["fields"] == {"routines": {"key": "errors.too_large", "params": {"max": 4}}}
    assert replace.status_code == 200
    assert len(kept) == 4


async def test_routines_over_the_free_plan_stay_when_limits_go_on(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    for n in range(4):
        assert (await put_routine(catalog_api, headers, f"r{n}")).status_code == 201

    await plan_limits_on(catalog_api)
    edited = await put_routine(catalog_api, headers, "r3", name="Still mine")
    fifth = await put_routine(catalog_api, headers, "r4")
    kept = (await catalog_api.client.get("/api/v1/me/routines", headers=headers)).json()

    assert edited.status_code == 200
    assert (fifth.status_code, error_code(fifth)) == (403, "premium_required")
    assert len(kept) == 4


async def test_updated_at_moves_when_only_the_exercises_change(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    exercises = [{"exercise_id": "preacher_curl", "sets": 5, "reps": "5", "rest_s": 90}]

    created = (await put_routine(catalog_api, headers, "r1")).json()
    edited = (await put_routine(catalog_api, headers, "r1", exercises=exercises)).json()

    assert created["updated_at"] < edited["updated_at"]
    assert (await catalog_api.client.get("/api/v1/me/routines", headers=headers)).json() == [edited]


async def test_an_unknown_exercise_is_refused(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    exercises = [{"exercise_id": "no_such_lift", "sets": 3, "reps": "8", "rest_s": 60}]

    response = await put_routine(catalog_api, headers, "r1", exercises=exercises)

    assert response.status_code == 422
    assert "exercises[0].exercise_id" in response.json()["error"]["fields"]


async def test_another_persons_routines_are_never_seen_or_changed(catalog_api: Api) -> None:
    asha = await signed_in(catalog_api)
    ravi = await signed_in(catalog_api, "ravi@example.com")
    await put_routine(catalog_api, asha, "shared_id")

    ravis_put = await put_routine(catalog_api, ravi, "shared_id", name="Ravi's")
    await catalog_api.client.delete("/api/v1/me/routines/shared_id", headers=ravi)

    assert ravis_put.status_code == 201  # his own routine with the same phone id
    asha_list = (await catalog_api.client.get("/api/v1/me/routines", headers=asha)).json()
    assert [r["name"] for r in asha_list] == ["My arm day"]


async def test_favourites_are_idempotent(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    url = "/api/v1/me/favorites"

    first = await catalog_api.client.put(f"{url}/face_pull", headers=headers)
    again = await catalog_api.client.put(f"{url}/face_pull", headers=headers)
    await catalog_api.client.put(f"{url}/barbell_squat", headers=headers)
    unknown = await catalog_api.client.put(f"{url}/no_such_lift", headers=headers)
    removed = await catalog_api.client.delete(f"{url}/face_pull", headers=headers)
    removed_again = await catalog_api.client.delete(f"{url}/face_pull", headers=headers)

    assert (first.status_code, again.status_code) == (204, 204)
    assert (unknown.status_code, list(unknown.json()["error"]["fields"])) == (422, ["exercise_id"])
    assert (removed.status_code, removed_again.status_code) == (204, 204)
    assert (await catalog_api.client.get(url, headers=headers)).json() == ["barbell_squat"]


GOALS = {
    "goal": "muscle_building",
    "experience": "intermediate",
    "days_per_week": 4,
    "workout_minutes": 60,
    "equipment_preset": "full_gym",
    "equipment_ids": ["barbell", "dumbbells"],
    "diet_type": "vegetarian",
    "diet_modifiers": ["high_protein"],
}


async def test_goals_are_saved_and_shown_in_me(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)

    saved = await catalog_api.client.put("/api/v1/me/goals", json=GOALS, headers=headers)
    unknown = await catalog_api.client.put(
        "/api/v1/me/goals", json=GOALS | {"equipment_ids": ["barbell", "rocket"]}, headers=headers
    )

    assert saved.status_code == 200, saved.json()
    assert unknown.status_code == 422
    assert "equipment_ids[1]" in unknown.json()["error"]["fields"]
    me = (await catalog_api.client.get("/api/v1/me", headers=headers)).json()
    assert me["goals"]["equipment_ids"] == ["barbell", "dumbbells"]


async def test_active_program(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    url = "/api/v1/me/active-program"

    chosen = await catalog_api.client.put(url, json={"program_id": "upper_lower_4day"}, headers=headers)
    unknown = await catalog_api.client.put(url, json={"program_id": "no_such_program"}, headers=headers)
    me = (await catalog_api.client.get("/api/v1/me", headers=headers)).json()
    cleared = await catalog_api.client.put(url, json={"program_id": None}, headers=headers)

    assert chosen.json() == {"program_id": "upper_lower_4day"}
    assert unknown.status_code == 422
    assert me["profile"]["active_program_id"] == "upper_lower_4day"
    assert cleared.status_code == 200
    me = (await catalog_api.client.get("/api/v1/me", headers=headers)).json()
    assert me["profile"]["active_program_id"] is None


async def test_a_premium_program_needs_premium_while_plan_limits_are_on(
    catalog_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = await signed_in(catalog_api)
    async with catalog_api.db() as session:
        premium_key = await session.scalar(
            text("SELECT key FROM workout_plans WHERE access = 'premium' AND key IS NOT NULL LIMIT 1")
        )
    if premium_key is None:
        pytest.skip("the seed has no premium program")

    without_limits = await catalog_api.client.put(
        "/api/v1/me/active-program", json={"program_id": premium_key}, headers=headers
    )
    await plan_limits_on(catalog_api)
    refused = await catalog_api.client.put(
        "/api/v1/me/active-program", json={"program_id": premium_key}, headers=headers
    )
    monkeypatch.setattr("app.services.users.plan_of", premium_plan)
    allowed = await catalog_api.client.put(
        "/api/v1/me/active-program", json={"program_id": premium_key}, headers=headers
    )

    assert without_limits.status_code == 200
    assert (refused.status_code, error_code(refused)) == (403, "premium_required")
    assert allowed.status_code == 200


async def test_routines_are_listed_newest_first(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    await put_routine(catalog_api, headers, "older", created_at="2026-11-01T09:00:00+05:30")
    await put_routine(catalog_api, headers, "newer", created_at="2026-11-02T09:00:00+05:30")

    listed = (await catalog_api.client.get("/api/v1/me/routines", headers=headers)).json()

    assert [r["id"] for r in listed] == ["newer", "older"]
