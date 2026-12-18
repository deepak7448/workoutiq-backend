"""NotificationPrefs (API.md §14, §20) against the phone: the six notifications.json types, copy_profile.json
`notifications[]` (the settings rows) and `settings_defaults.new_user.notifications`, the phone's own defaults
(app_rules.json `notification_defaults`), the sample person's demo.json `settings.notifications`, and the map
the phone keeps (SettingsService.notifications, written by notifications_controller.dart) and sends
(ProfileSync, profile_sync.dart)."""

import json
import re
from pathlib import Path
from typing import Any

import pytest
from httpx import Response

from app.core.config import Settings
from app.core.seed_files import read_seed_json
from app.schemas.notifications import NotificationPrefs
from app.services import rate_limit
from tests.conftest import Api
from tests.contract.test_error_bodies import assert_error
from tests.helpers import signed_in
from tests.integration.test_auth import suspend

pytestmark = pytest.mark.contract

URL = "/api/v1/notifications/preferences"
SWITCH_AND_TIME = {"enabled", "reminder_time"}
PHONE = Path(__file__).resolve().parents[3] / "workoutiq-mobile"
PHONE_LIB = PHONE / "lib"
# The phone's notification types: the server never reads them, so they are checked in the source.
DESIGN_DATA = PHONE.parent / "fitzone-design" / "data"
PHONE_RULES = json.loads((PHONE / "assets" / "data" / "app_rules.json").read_text())


def seed(settings: Settings, name: str) -> Any:
    return read_seed_json(settings.seed_data_dir, name)


@pytest.fixture
def new_user(settings: Settings) -> NotificationPrefs:
    return NotificationPrefs.new_user(seed(settings, "copy_profile.json"))


def phone_map(settings: Settings, step: str) -> dict[str, Any]:
    """SettingsService.notifications after `step`, as notifications_controller.dart writes it:
    - `fresh`: nothing stored yet;
    - `off_first`: Allow notifications turned off (or refused because notifications failed) before it was
      ever on: only `enabled: false`;
    - `on_first`: turned on the first time: every type missing gets its app_rules.json default, then
      `enabled: true`; `reminder_time` is not written (the screen falls back to "18:00");
    - `time_picked`: then a time picked, zero-padded "HH:MM" (setReminderTime);
    - `demo`: the sample person's choices, a whole map with everything chosen."""
    defaults = PHONE_RULES["notification_defaults"]
    maps: dict[str, dict[str, Any]] = {
        "demo": seed(settings, "demo.json")["settings"]["notifications"],
        "fresh": {},
        "off_first": {"enabled": False},
        "on_first": {**defaults, "enabled": True},
        "time_picked": {**defaults, "enabled": True, "reminder_time": "06:05"},
    }
    return maps[step]


async def put(api: Api, headers: dict[str, str], body: Any) -> Response:
    return await api.client.put(URL, headers=headers, json=body)


# --- the phone's files ---


def test_one_switch_per_notification_type(settings: Settings) -> None:
    types = {kind["id"] for kind in read_seed_json(DESIGN_DATA, "notifications.json")["types"]}
    rows = {row["id"] for row in seed(settings, "copy_profile.json")["notifications"]}

    assert set(NotificationPrefs.model_fields) - SWITCH_AND_TIME == types == rows


def test_the_only_time_setting_is_reminder_time(settings: Settings, new_user: NotificationPrefs) -> None:
    """A type with its own time reads it from the settings map (notification_plan.dart `time_setting`), so
    every such key must be in the document or it is lost on a new phone."""
    types = read_seed_json(DESIGN_DATA, "notifications.json")["types"]
    time_settings = {kind["time_setting"] for kind in types if kind.get("time_setting")}

    assert time_settings == {"reminder_time"}
    assert all(kind["time_default"] == new_user.reminder_time for kind in types if kind.get("time_setting"))


async def test_a_new_user_gets_copy_profiles_defaults_not_saved(
    api: Api, new_user: NotificationPrefs
) -> None:
    """The server reads copy_profile.json at start-up; `saved: false` tells the phone to keep its own."""
    got = (await api.client.get(URL, headers=await signed_in(api))).json()

    assert got == {**new_user.model_dump(), "saved": False}
    assert got["enabled"] is False


def test_every_time_the_phone_can_pick_is_accepted(new_user: NotificationPrefs) -> None:
    """setReminderTime writes the 24-hour picker's hour and minute zero-padded; the server takes all 1,440."""
    for hour in range(24):
        for minute in range(60):
            NotificationPrefs(**{**new_user.model_dump(), "reminder_time": f"{hour:02d}:{minute:02d}"})


def test_the_openapi_document_requires_every_field(openapi: dict[str, Any]) -> None:
    schema = openapi["components"]["schemas"]["NotificationPrefs"]

    assert set(schema["required"]) == set(NotificationPrefs.model_fields)
    assert schema["additionalProperties"] is False
    assert {name for name, prop in schema["properties"].items() if prop["type"] == "boolean"} == set(
        NotificationPrefs.model_fields
    ) - {"reminder_time"}


# --- what the phone would send ---


@pytest.mark.parametrize("step", ["time_picked", "demo"])
async def test_a_whole_phone_map_round_trips(api: Api, settings: Settings, step: str) -> None:
    headers = await signed_in(api)
    body = phone_map(settings, step)

    saved = await put(api, headers, body)

    assert saved.status_code == 200, saved.text
    assert saved.json() == {**body, "saved": True}
    assert (await api.client.get(URL, headers=headers)).json() == {**body, "saved": True}


async def test_a_new_phone_gets_what_it_would_have_chosen(api: Api, settings: Settings) -> None:
    """GET before any PUT, then the phone's first "Allow notifications" (which only fills keys it lacks)
    gives the same switches the phone would have set by itself."""
    headers = await signed_in(api)

    got = (await api.client.get(URL, headers=headers)).json()

    assert got.pop("saved") is False
    assert {**got, "enabled": True} == {**phone_map(settings, "on_first"), "reminder_time": "18:00"}


PROFILE_SYNC = (PHONE_LIB / "app" / "data" / "services" / "profile_sync.dart").read_text()


def sent_by_the_phone(stored: dict[str, Any]) -> dict[str, Any]:
    """`ProfileSync._notifications()`: a key the phone never stored goes as off, the time as 18:00."""
    types = set(NotificationPrefs.model_fields) - SWITCH_AND_TIME
    switches = {name: stored.get(name) is True for name in {"enabled", *types}}
    return switches | {"reminder_time": stored.get("reminder_time", "18:00")}


def test_the_phone_fills_in_every_key() -> None:
    body = re.search(r"Json\? _notifications\(\) \{(.*?)\n  \}", PROFILE_SYNC, re.DOTALL)
    listed = re.search(r"_notificationTypes = [^\[{]*[\[{]([^\]}]*)[\]}]", PROFILE_SYNC)
    assert body
    assert listed

    assert "if (n.isEmpty) return null" in body.group(1)  # nothing chosen yet: nothing is sent
    assert "n['reminder_time'] as String? ?? '18:00'" in body.group(1)
    assert set(re.findall(r"'(\w+)'", listed.group(1))) == (
        set(NotificationPrefs.model_fields) - SWITCH_AND_TIME
    )


@pytest.mark.parametrize("step", ["off_first", "on_first"])
async def test_a_partly_set_phone_map_is_accepted(api: Api, settings: Settings, step: str) -> None:
    body = sent_by_the_phone(phone_map(settings, step))

    response = await put(api, await signed_in(api), body)

    assert response.status_code == 200, response.text
    assert response.json() == {**body, "saved": True}


async def test_a_partly_set_map_names_every_missing_key(api: Api, settings: Settings) -> None:
    """A client that leaves keys out sees which ones in the 422."""
    headers = await signed_in(api)

    error = assert_error(await put(api, headers, phone_map(settings, "off_first")), 422, "validation_failed")

    assert set(error["fields"]) == set(NotificationPrefs.model_fields) - {"enabled"}
    assert {field["key"] for field in error["fields"].values()} == {"errors.field_required"}


def test_the_phone_calls_the_preferences_routes() -> None:
    callers = [
        path for path in PHONE_LIB.rglob("*.dart") if "/v1/notifications/preferences" in path.read_text()
    ]

    assert callers


# --- statuses the phone maps (API.md §4.6) ---


async def test_signed_out_is_401(api: Api, new_user: NotificationPrefs) -> None:
    for method in ("GET", "PUT"):
        assert_error(
            await api.client.request(method, URL, json=new_user.model_dump()), 401, "unauthenticated"
        )


async def test_a_suspended_account_is_403(api: Api, new_user: NotificationPrefs) -> None:
    headers = await signed_in(api)
    await suspend(api, "asha@example.com")

    assert_error(await api.client.get(URL, headers=headers), 403, "account_suspended")
    assert_error(await put(api, headers, new_user.model_dump()), 403, "account_suspended")


async def test_an_oversized_body_is_413(api: Api, new_user: NotificationPrefs) -> None:
    headers = await signed_in(api)
    body = {**new_user.model_dump(), "padding": "x" * 1_000_001}

    assert_error(await put(api, headers, body), 413, "payload_too_large")


async def test_too_many_writes_is_429_with_retry_after(api: Api, new_user: NotificationPrefs) -> None:
    headers = await signed_in(api)
    user_id = (await api.client.get("/api/v1/me", headers=headers)).json()["id"]
    # PUT shares the sync bucket (ARCHITECTURE §9, 120 / min): a workout sync can use it up.
    for _request in range(120):
        await rate_limit.retry_after(api.app.state.redis, f"sync:{user_id}", 120, 60)

    response = await put(api, headers, new_user.model_dump())

    assert_error(response, 429, "rate_limited")
    assert int(response.headers["Retry-After"]) > 0


async def test_a_database_outage_is_503_with_retry_after(
    api: Api, new_user: NotificationPrefs, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refused(*args: Any, **kwargs: Any) -> Any:
        raise ConnectionRefusedError("database down")

    headers = await signed_in(api)
    monkeypatch.setattr("app.repositories.notifications.save", refused)

    response = await put(api, headers, new_user.model_dump())

    assert_error(response, 503, "unavailable")
    assert int(response.headers["Retry-After"]) > 0
