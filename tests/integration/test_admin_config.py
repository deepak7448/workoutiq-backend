"""The admin's Config screen: GET /v1/admin/config and PATCH /v1/admin/config/{key} (API.md §19)."""

from typing import Any

import pytest
from sqlalchemy import select

from app.models.auth import AuditLog
from app.models.configuration import Configuration
from tests.conftest import Api
from tests.helpers import bearer, error_code, login, sign_up
from tests.integration.test_auth_admin import STAFF_EMAIL, admin_login, cookie_header, csrf_of, make_staff

pytestmark = pytest.mark.integration

CONFIG = "/api/v1/admin/config"
NEW_VALUES: list[tuple[str, Any]] = [
    ("coach_enabled", False),
    ("form_check_enabled", False),
    ("maintenance_message", "Back at 18:00 IST."),
    ("min_app_version", "1.2.0"),
    ("client_names", {"mobile": "the workoutIQ app", "admin": "the admin site"}),
    (
        "limits",
        {
            "workout": {
                "max_kg": 500,
                "max_reps": 1200,
                "max_duration_s": 7200,
                "max_exercises": 30,
                "max_sets_per_exercise": 20,
            },
            "daily": {
                "workouts": 20,
                "health_uploads": 100,
                "new_activity_sessions": 200,
                "new_meals": 100,
                "new_photos": 10,
            },
        },
    ),
    ("image_sizes", {"photo_max_side": 1024, "thumb_side": 300, "avatar_side": 256, "webp_quality": 70}),
    (
        "plans",
        {"limits_enabled": True, "free_routines": 5, "free_progress_ranges": ["week", "month", "year"]},
    ),
    (
        "uploads",
        {
            "photo_max_mb": 5,
            "max_photos_total": 500,
            "image_max_mb": 4,
            "image_min_px": 800,
            "video_max_mb": 50,
            "video_max_s": 30,
        },
    ),
    ("sandbox_purchase_accounts", ["7f6c8a5e-2a0e-4d55-9f1e-2c9f8b1d3e4a"]),
    ("own_items", {"max_foods": 50, "max_exercises": 20}),
]


async def staff_headers(api: Api, role: str = "admin") -> dict[str, str]:
    await make_staff(api, role)
    signed_in = await admin_login(api)
    return cookie_header(signed_in) | {"X-CSRF-Token": csrf_of(signed_in)}


async def patch(api: Api, headers: dict[str, str], key: str, value: Any) -> Any:
    return await api.client.patch(f"{CONFIG}/{key}", headers=headers, json={"value": value})


async def test_get_returns_the_values_and_the_rules(api: Api) -> None:
    headers = await staff_headers(api)

    response = await api.client.get(CONFIG, headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert body["values"]["limits"]["workout"]["max_kg"] == 1000
    assert body["values"]["client_names"] == {"mobile": "the app", "admin": "the admin site"}
    assert body["limits_ranges"]["workout"]["max_kg"] == {"min": 100, "max": 1000}
    assert body["values"]["own_items"] == {"max_foods": 200, "max_exercises": 100}
    assert body["limits_ranges"]["own_items"] == {
        "max_foods": {"min": 10, "max": 1000},
        "max_exercises": {"min": 10, "max": 500},
    }
    assert body["maintenance_message_max_chars"] == 160
    assert body["client_name_max_chars"] == 40
    # The admin checks names with the same pattern, as `new RegExp(pattern, "u")`.
    assert body["maintenance_message_forbidden_pattern"].startswith("[\\x00-\\x09\\x0b")
    assert body["client_name_pattern"] == "^[\\p{L}\\p{M}\\p{N} ()'\u2019-]+$"
    assert "catalog_version" not in body["values"]


async def test_signed_out_is_401(api: Api) -> None:
    assert (await api.client.get(CONFIG)).status_code == 401


@pytest.mark.parametrize("role", ["content_editor", "support", None])
async def test_others_are_403(api: Api, role: str | None) -> None:
    if role:
        headers = await staff_headers(api, role)
    else:
        headers = bearer((await sign_up(api, "person@example.com"))["tokens"])

    read = await api.client.get(CONFIG, headers=headers)
    write = await patch(api, headers, "coach_enabled", False)

    assert (read.status_code, write.status_code) == (403, 403)
    assert error_code(write) == "forbidden"


@pytest.mark.parametrize(("key", "value"), NEW_VALUES, ids=[key for key, _ in NEW_VALUES])
async def test_each_key_saves_audits_and_applies_at_once(api: Api, key: str, value: Any) -> None:
    headers = await staff_headers(api)
    before = (await api.client.get(CONFIG, headers=headers)).json()["values"][key]

    response = await patch(api, headers, key, value)

    assert response.status_code == 200, response.text
    assert response.json()["values"][key] == value
    async with api.db() as session:
        row = await session.get(Configuration, key)
        audit = (await session.scalars(select(AuditLog).where(AuditLog.action == "config.set"))).one()
    assert row is not None
    assert row.value == value
    assert row.updated_by is not None
    assert (audit.target_type, audit.target_id, audit.actor_role) == ("configuration", key, "admin")
    assert audit.details == {"old": before, "new": value}
    # The same process uses it on the next request, without waiting for the cache.
    public = (await api.client.get("/api/v1/meta/app-config")).json()
    if key == "limits":
        assert public["limits"] == {"workout": value["workout"]}
    elif key == "uploads":
        # The phone sees its own limits; the admin's upload limits come with its lookups.
        shown = {name: public["uploads"][name] for name in value if name in public["uploads"]}
        assert shown == {"photo_max_mb": 5, "max_photos_total": 500}
    elif key in public:  # the others are server-only
        assert public[key] == value


@pytest.mark.parametrize(
    ("key", "value", "fields"),
    [
        ("coach_enabled", "yes", {"coach_enabled": "errors.field_invalid"}),
        ("maintenance_message", "x" * 161, {"maintenance_message": "errors.too_long"}),
        ("min_app_version", "1.2", {"min_app_version": "errors.field_invalid"}),
        (
            "client_names",
            {"mobile": "the app\r\nBcc: x", "admin": "x" * 41},
            {
                "client_names.mobile": "errors.field_invalid",
                "client_names.admin": "errors.too_long",
            },
        ),
        ("client_names", {"mobile": "the app"}, {"client_names.admin": "errors.field_required"}),
    ],
)
async def test_a_bad_value_is_422_with_its_path(
    api: Api, key: str, value: Any, fields: dict[str, str]
) -> None:
    headers = await staff_headers(api)

    response = await patch(api, headers, key, value)

    assert response.status_code == 422
    assert error_code(response) == "validation_failed"
    assert {path: problem["key"] for path, problem in response.json()["error"]["fields"].items()} == fields


async def test_a_limit_outside_its_range_is_422(api: Api) -> None:
    headers = await staff_headers(api)
    limits = dict(NEW_VALUES)["limits"]
    workout = limits["workout"] | {"max_kg": 2000, "max_reps": 10, "max_exercises": "30"}
    daily = limits["daily"] | {"workouts": 101}  # one over the ceiling

    response = await patch(api, headers, "limits", {"workout": workout, "daily": daily})

    assert response.status_code == 422
    assert response.json()["error"]["fields"] == {
        "limits.workout.max_kg": {"key": "errors.too_large", "params": {"max": 1000}},
        "limits.workout.max_reps": {"key": "errors.too_small", "params": {"min": 600}},
        "limits.workout.max_exercises": {"key": "errors.field_invalid", "params": {}},  # strict: no "30"
        "limits.daily.workouts": {"key": "errors.too_large", "params": {"max": 100}},
    }
    async with api.db() as session:
        assert await session.get(Configuration, "limits") is None


async def test_image_sizes_outside_their_ranges_are_422(api: Api) -> None:
    headers = await staff_headers(api)
    value = {"photo_max_side": 4096, "thumb_side": 100, "avatar_side": 2000, "webp_quality": 99}

    response = await patch(api, headers, "image_sizes", value)

    assert response.status_code == 422
    assert response.json()["error"]["fields"] == {
        "image_sizes.photo_max_side": {"key": "errors.too_large", "params": {"max": 2048}},
        "image_sizes.thumb_side": {"key": "errors.too_small", "params": {"min": 200}},
        "image_sizes.avatar_side": {"key": "errors.too_large", "params": {"max": 1024}},
        "image_sizes.webp_quality": {"key": "errors.too_large", "params": {"max": 95}},
    }


async def test_own_items_outside_their_ranges_are_422(api: Api) -> None:
    headers = await staff_headers(api)

    response = await patch(api, headers, "own_items", {"max_foods": 1001, "max_exercises": 9})

    assert response.status_code == 422
    assert response.json()["error"]["fields"] == {
        "own_items.max_foods": {"key": "errors.too_large", "params": {"max": 1000}},
        "own_items.max_exercises": {"key": "errors.too_small", "params": {"min": 10}},
    }


@pytest.mark.parametrize("ranges", [[], ["week", "week"], ["decade"]], ids=["empty", "repeated", "unknown"])
async def test_free_progress_ranges_must_be_known_and_distinct(api: Api, ranges: list[str]) -> None:
    headers = await staff_headers(api)

    response = await patch(
        api,
        headers,
        "plans",
        {"limits_enabled": True, "free_routines": 3, "free_progress_ranges": ranges},
    )

    assert response.status_code == 422
    assert list(response.json()["error"]["fields"]) in (
        ["plans.free_progress_ranges"],
        ["plans.free_progress_ranges[1]"],
        ["plans.free_progress_ranges[0]"],
    )


@pytest.mark.parametrize(
    ("accounts", "path"),
    [
        pytest.param(
            ["7F6C8A5E-2A0E-4D55-9F1E-2C9F8B1D3E4A"], "sandbox_purchase_accounts[0]", id="upper case"
        ),
        pytest.param(["someone@example.com"], "sandbox_purchase_accounts[0]", id="not a user id"),
        pytest.param(
            ["7f6c8a5e-2a0e-4d55-9f1e-2c9f8b1d3e4a"] * 2, "sandbox_purchase_accounts", id="repeated"
        ),
        pytest.param(
            [f"00000000-0000-0000-0000-{n:012d}" for n in range(51)], "sandbox_purchase_accounts", id="51"
        ),
    ],
)
async def test_sandbox_accounts_are_a_short_list_of_user_ids(
    api: Api, accounts: list[str], path: str
) -> None:
    headers = await staff_headers(api)

    response = await patch(api, headers, "sandbox_purchase_accounts", accounts)

    assert response.status_code == 422
    assert list(response.json()["error"]["fields"]) == [path]


@pytest.mark.parametrize("key", ["catalog_version", "nope"])
async def test_keys_the_admin_cant_set_are_422(api: Api, key: str) -> None:
    headers = await staff_headers(api)

    response = await patch(api, headers, key, 7)

    assert response.status_code == 422
    assert error_code(response) == "validation_failed"
    async with api.db() as session:
        assert (await session.scalars(select(AuditLog).where(AuditLog.action == "config.set"))).all() == []


async def test_a_write_without_the_csrf_header_is_refused(api: Api) -> None:
    await make_staff(api)
    headers = cookie_header(await admin_login(api, STAFF_EMAIL))

    response = await patch(api, headers, "coach_enabled", False)

    assert response.status_code == 403
    assert error_code(response) == "csrf_failed"


@pytest.mark.parametrize(
    "version",
    ["\u0661.\u0662.\u0663", "1.2.\u0663", "12345.0.0", "1.2.3\n", "1" * 100_000],
    ids=["arabic-indic", "one arabic-indic digit", "five digits", "trailing newline", "100k characters"],
)
async def test_a_version_is_ascii_digits_of_up_to_four(api: Api, version: str) -> None:
    headers = await staff_headers(api)

    response = await patch(api, headers, "min_app_version", version)

    assert response.status_code == 422
    assert list(response.json()["error"]["fields"]) == ["min_app_version"]


@pytest.mark.parametrize(
    "message",
    [
        "\x00",
        "Back\x07 soon",
        "Back\tsoon",
        "Back\r\nsoon",
        "Back\x0b soon",
        "\x7f",
        "Back\x85soon",
        "Back\x9f soon",
        "\u202eBack soon",
        "Back\u2066 soon",
        "Back\u2028soon",
        "Back\u2029soon",
    ],
    ids=["NUL", "bell", "tab", "CR", "vertical tab", "DEL", "NEL (C1)", "C1 end", "RLO", "LRI", "LS", "PS"],
)
async def test_a_maintenance_message_with_hidden_characters_is_422(api: Api, message: str) -> None:
    headers = await staff_headers(api)

    response = await patch(api, headers, "maintenance_message", message)

    assert response.status_code == 422  # NUL too, not a 500 from Postgres
    assert response.json()["error"]["fields"] == {
        "maintenance_message": {"key": "errors.field_invalid", "params": {}}
    }


async def test_a_maintenance_message_may_have_lines(api: Api) -> None:
    headers = await staff_headers(api)

    response = await patch(api, headers, "maintenance_message", "Back at 18:00.\nThanks for waiting.")

    assert response.status_code == 200


@pytest.mark.parametrize(
    "name",
    [
        "https://evil.example",
        "evil.example",
        "me@evil.example",
        '<a href="x">the app</a>',
        "\u202eppa eht",
        "the\u200bapp",
        "the\u2028app",
        "the\u0085app",
        "the_app",
    ],
    ids=[
        "url",
        "domain",
        "email",
        "html link",
        "RLO",
        "zero-width space",
        "line separator",
        "NEL",
        "underscore",
    ],
)
async def test_a_client_name_outside_the_allow_list_is_422(api: Api, name: str) -> None:
    headers = await staff_headers(api)

    response = await patch(api, headers, "client_names", {"mobile": name, "admin": "the admin site"})

    assert response.status_code == 422
    assert response.json()["error"]["fields"] == {
        "client_names.mobile": {"key": "errors.field_invalid", "params": {}}
    }


@pytest.mark.parametrize(
    "name",
    [
        "the app",
        "the admin site",
        "\u0935\u0930\u094d\u0915\u0906\u0909\u091f \u0910\u092a",
        "Riya\u2019s phone (old)",
    ],
)
async def test_ordinary_client_names_pass(api: Api, name: str) -> None:
    headers = await staff_headers(api)

    response = await patch(api, headers, "client_names", {"mobile": name, "admin": "the admin site"})

    assert response.status_code == 200, response.text
    assert response.json()["values"]["client_names"]["mobile"] == name


@pytest.mark.parametrize("blank", ["   ", " \u2003 "])
async def test_a_blank_client_name_is_422(api: Api, blank: str) -> None:
    headers = await staff_headers(api)

    response = await patch(api, headers, "client_names", {"mobile": blank, "admin": "the admin site"})

    assert response.status_code == 422
    assert list(response.json()["error"]["fields"]) == ["client_names.mobile"]


async def test_a_client_name_is_stored_stripped(api: Api) -> None:
    headers = await staff_headers(api)

    response = await patch(api, headers, "client_names", {"mobile": "  the app ", "admin": "the admin site"})

    assert response.json()["values"]["client_names"]["mobile"] == "the app"
    async with api.db() as session:
        row = await session.get(Configuration, "client_names")
    assert row is not None
    assert row.value["mobile"] == "the app"


async def test_an_unknown_body_field_is_422(api: Api) -> None:
    headers = await staff_headers(api)

    response = await api.client.patch(
        f"{CONFIG}/coach_enabled", headers=headers, json={"value": False, "key": "limits"}
    )

    assert response.status_code == 422


async def test_staff_signed_in_on_the_phone_are_users_there(api: Api) -> None:
    """User decision 2026-12-10: staff permissions only in an admin-site sign-in."""
    await make_staff(api)
    phone = bearer((await login(api.client, STAFF_EMAIL)).json()["tokens"])

    read = await api.client.get(CONFIG, headers=phone)
    write = await patch(api, phone, "coach_enabled", False)
    me = await api.client.get("/api/v1/me", headers=phone)

    assert (read.status_code, write.status_code) == (403, 403)
    assert (error_code(read), error_code(write)) == ("forbidden", "forbidden")
    assert me.status_code == 200
    async with api.db() as session:
        assert await session.get(Configuration, "coach_enabled") is None

    admin_site = await admin_login(api)  # the same person on the admin site (replaces the phone sign-in)
    headers = cookie_header(admin_site) | {"X-CSRF-Token": csrf_of(admin_site)}
    assert (await api.client.get(CONFIG, headers=headers)).status_code == 200
    assert (await patch(api, headers, "coach_enabled", False)).status_code == 200
