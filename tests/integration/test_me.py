"""/v1/me, profile, settings, consents (API §5)."""

from datetime import date

import pytest

from tests.conftest import Api
from tests.helpers import bearer, error_code, sign_up

pytestmark = pytest.mark.integration


async def signed_in(api: Api, email: str = "asha@example.com") -> dict[str, str]:
    return bearer((await sign_up(api, email))["tokens"])


async def test_patch_profile_changes_only_sent_fields(api: Api) -> None:
    headers = await signed_in(api)

    response = await api.client.patch(
        "/api/v1/me/profile", headers=headers, json={"height_cm": 172.5, "units": "lb"}
    )

    assert response.status_code == 200
    profile = response.json()
    assert profile["height_cm"] == 172.5
    assert profile["units"] == "lb"
    assert profile["full_name"] == "Asha"  # untouched


@pytest.mark.parametrize(
    ("body", "field", "key"),
    [
        (
            {"date_of_birth": date.today().replace(year=date.today().year - 10).isoformat()},
            "date_of_birth",
            "errors.age_under_18",
        ),
        ({"height_cm": 300}, "height_cm", "errors.too_large"),
        ({"plan": "premium"}, "plan", "errors.field_invalid"),
        ({"gender": "other"}, "gender", "errors.field_invalid"),
    ],
)
async def test_patch_profile_validation(api: Api, body: dict[str, object], field: str, key: str) -> None:
    headers = await signed_in(api)

    response = await api.client.patch("/api/v1/me/profile", headers=headers, json=body)

    assert response.status_code == 422
    assert response.json()["error"]["fields"][field]["key"] == key


async def test_settings_partial_update(api: Api) -> None:
    headers = await signed_in(api)

    response = await api.client.put("/api/v1/me/settings", headers=headers, json={"hr_to_account": True})

    assert response.status_code == 200
    assert response.json() == {
        "theme": "dark",
        "language": "en",
        "hr_to_account": True,
        "activity_to_account": False,
        "water_target_glasses": None,
        "saved_muscles": [],
        "meal_plans": {},
        "saved_programs": [],
        "program_days": {},
    }


async def test_water_target_and_saved_muscles(api: Api) -> None:
    headers, other = await signed_in(api), await signed_in(api, "other@example.com")
    chosen = {"water_target_glasses": 11, "saved_muscles": ["trapezius", "latissimus_dorsi"]}

    saved = await api.client.put("/api/v1/me/settings", headers=headers, json=chosen)
    mine = (await api.client.get("/api/v1/me", headers=headers)).json()["settings"]
    theirs = (await api.client.get("/api/v1/me", headers=other)).json()["settings"]
    # Null: back to the app's suggestion; what isn't sent stays.
    cleared = await api.client.put(
        "/api/v1/me/settings", headers=headers, json={"water_target_glasses": None}
    )

    assert saved.status_code == 200
    assert mine == saved.json()
    assert chosen.items() <= mine.items()
    assert (theirs["water_target_glasses"], theirs["saved_muscles"]) == (None, [])
    assert cleared.json() == {**mine, "water_target_glasses": None}


IDLI = {"food_id": "idli", "portion_id": "g", "quantity": 100.0}


def plan_meal(**changes: object) -> dict[str, object]:
    meal = {"servings": 1.5, "items": [IDLI], "slot": "snack", "name": "Idli plate", **changes}
    return {"meal_plans": {"veg_day": {"own_1": meal}}}


async def test_meal_plan_changes(api: Api) -> None:
    headers, other = await signed_in(api), await signed_in(api, "other@example.com")
    body = plan_meal()
    removed = {"servings": 1.0, "items": [], "slot": None, "name": None}
    body["meal_plans"]["veg_day"]["lunch"] = removed  # type: ignore[index]

    saved = await api.client.put("/api/v1/me/settings", headers=headers, json=body)
    mine = (await api.client.get("/api/v1/me", headers=headers)).json()["settings"]
    theirs = (await api.client.get("/api/v1/me", headers=other)).json()["settings"]
    elsewhere = await api.client.put("/api/v1/me/settings", headers=headers, json={"theme": "light"})
    undone = await api.client.put("/api/v1/me/settings", headers=headers, json={"meal_plans": {}})

    assert saved.status_code == 200
    assert mine["meal_plans"] == saved.json()["meal_plans"] == body["meal_plans"]
    assert theirs["meal_plans"] == {}
    assert elsewhere.json()["meal_plans"] == body["meal_plans"]
    assert undone.json()["meal_plans"] == {}


async def test_saved_programs_and_program_days(api: Api) -> None:
    headers, other = await signed_in(api), await signed_in(api, "other@example.com")
    chosen = {
        "saved_programs": ["upper_body_2day"],
        "program_days": {"upper_body_2day": {"tue": "ub_a", "sat": "ub_b"}},
    }

    saved = await api.client.put("/api/v1/me/settings", headers=headers, json=chosen)
    mine = (await api.client.get("/api/v1/me", headers=headers)).json()["settings"]
    theirs = (await api.client.get("/api/v1/me", headers=other)).json()["settings"]

    assert saved.status_code == 200
    assert mine == saved.json()
    assert chosen.items() <= mine.items()
    assert (theirs["saved_programs"], theirs["program_days"]) == ([], {})


@pytest.mark.parametrize(
    ("body", "field"),
    [
        (plan_meal(servings=5), "meal_plans.veg_day.own_1.servings"),
        (plan_meal(items=[IDLI | {"quantity": 0}]), "meal_plans.veg_day.own_1.items[0].quantity"),
        (plan_meal(items=[IDLI] * 201), "meal_plans.veg_day.own_1.items"),
        (plan_meal(slot="brunch"), "meal_plans.veg_day.own_1.slot"),
        (plan_meal(name="x" * 41), "meal_plans.veg_day.own_1.name"),
        ({"meal_plans": {f"plan_{i}": {} for i in range(51)}}, "meal_plans"),
        ({"language": "hi"}, "language"),  # English only (user, 2026-12-23)
        ({"water_target_glasses": 0}, "water_target_glasses"),
        ({"water_target_glasses": 61}, "water_target_glasses"),
        ({"saved_muscles": ["trapezius"] * 201}, "saved_muscles"),
        ({"saved_muscles": ["not a key"]}, "saved_muscles[0]"),
        ({"saved_muscles": None}, "saved_muscles"),
        ({"saved_programs": ["ppl_3day"] * 201}, "saved_programs"),
        ({"program_days": {f"program_{i}": {} for i in range(51)}}, "program_days"),
        ({"program_days": {"ppl_3day": {"mon": "not a key"}}}, "program_days.ppl_3day.mon"),
    ],
)
async def test_settings_validation(api: Api, body: dict[str, object], field: str) -> None:
    headers = await signed_in(api)

    response = await api.client.put("/api/v1/me/settings", headers=headers, json=body)

    assert response.status_code == 422
    assert field in response.json()["error"]["fields"]


async def test_consents_are_the_callers_own(api: Api) -> None:
    mine = await signed_in(api)
    other = await signed_in(api, "other@example.com")

    added = await api.client.post(
        "/api/v1/me/consents", headers=mine, json={"kind": "terms", "version": "v2"}
    )
    listed = await api.client.get("/api/v1/me/consents", headers=other)

    assert added.status_code == 201
    assert added.json()["version"] == "v2"
    assert [item["version"] for item in listed.json()["items"]] == ["v1", "v1"]


async def test_me_needs_a_token(api: Api) -> None:
    response = await api.client.get("/api/v1/me")

    assert response.status_code == 401
    assert error_code(response) == "unauthenticated"


async def test_prefer_not_to_say_is_kept_as_the_answer(api: Api) -> None:
    """onboarding.json stores the answer as given; formulas treat it as not known."""
    headers = await signed_in(api)

    response = await api.client.patch(
        "/api/v1/me/profile", headers=headers, json={"gender": "prefer_not_to_say"}
    )

    assert response.status_code == 200
    assert response.json()["gender"] == "prefer_not_to_say"
