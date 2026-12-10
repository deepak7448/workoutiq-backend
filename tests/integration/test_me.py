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
        ({"sex_for_formulas": "other"}, "sex_for_formulas", "errors.field_invalid"),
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
    }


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
        "/api/v1/me/profile", headers=headers, json={"sex_for_formulas": "prefer_not_to_say"}
    )

    assert response.status_code == 200
    assert response.json()["sex_for_formulas"] == "prefer_not_to_say"
