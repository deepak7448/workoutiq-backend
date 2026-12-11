"""Notification preferences (API.md §14, DECISIONS D-3 = A: stored only)."""

from typing import Any

import pytest
from sqlalchemy import delete, func, select

from app.models.auth import User
from app.models.notifications import NotificationPreferences
from tests.conftest import Api
from tests.helpers import error_code, signed_in

pytestmark = pytest.mark.integration

URL = "/api/v1/notifications/preferences"
NEW_USER = {
    "enabled": False,
    "reminder_time": "18:00",
    "workout_reminders": True,
    "scheduled_workouts": True,
    "hydration_reminders": False,
    "workout_completion": True,
    "progress_reports": True,
    "personal_records": True,
}


NOT_SAVED = {**NEW_USER, "saved": False}  # GET before any PUT


def prefs(**changes: Any) -> dict[str, Any]:
    return {**NEW_USER, "enabled": True, **changes}


def saved(body: dict[str, Any]) -> dict[str, Any]:
    return {**body, "saved": True}


async def saved_rows(api: Api) -> int:
    async with api.db() as session:
        return await session.scalar(select(func.count()).select_from(NotificationPreferences)) or 0


async def test_new_user_gets_the_defaults_with_notifications_off_and_no_row(api: Api) -> None:
    headers = await signed_in(api)

    response = await api.client.get(URL, headers=headers)

    assert response.status_code == 200
    assert response.json() == NOT_SAVED
    assert await saved_rows(api) == 0  # a read writes nothing


async def test_put_then_get_round_trips_the_whole_document(api: Api) -> None:
    headers = await signed_in(api)
    body = prefs(reminder_time="07:05", hydration_reminders=True, progress_reports=False)

    put = await api.client.put(URL, headers=headers, json=body)
    got = await api.client.get(URL, headers=headers)

    assert put.status_code == 200
    assert put.json() == got.json() == saved(body)


async def test_put_replaces_everything_and_repeats_are_harmless(api: Api) -> None:
    headers = await signed_in(api)
    first = prefs(reminder_time="06:00")
    second = prefs(enabled=False, reminder_time="23:59", personal_records=False)

    await api.client.put(URL, headers=headers, json=first)
    replaced = await api.client.put(URL, headers=headers, json=second)
    # A retry of the same body (an Idempotency-Key is neither needed nor refused) answers the same.
    repeat = await api.client.put(URL, headers={**headers, "Idempotency-Key": "any-key-1"}, json=second)

    assert replaced.status_code == repeat.status_code == 200
    assert replaced.json() == repeat.json() == saved(second)
    assert (await api.client.get(URL, headers=headers)).json() == saved(second)
    assert await saved_rows(api) == 1


async def test_preferences_are_the_callers_own(api: Api) -> None:
    mine = await signed_in(api)
    other = await signed_in(api, "other@example.com")

    await api.client.put(URL, headers=mine, json=prefs(reminder_time="05:45"))

    assert (await api.client.get(URL, headers=other)).json() == NOT_SAVED
    await api.client.put(URL, headers=other, json=prefs(enabled=False))
    assert (await api.client.get(URL, headers=mine)).json() == saved(prefs(reminder_time="05:45"))


@pytest.mark.parametrize("method", ["GET", "PUT"])
async def test_needs_a_signed_in_user(api: Api, method: str) -> None:
    response = await api.client.request(method, URL, json=prefs())

    assert response.status_code == 401
    assert error_code(response) == "unauthenticated"


@pytest.mark.parametrize(
    ("body", "field", "key"),
    [
        ({**prefs(), "quiet_hours": True}, "quiet_hours", "errors.field_invalid"),
        (
            {k: v for k, v in prefs().items() if k != "hydration_reminders"},
            "hydration_reminders",
            "errors.field_required",
        ),
        (prefs(reminder_time="24:00"), "reminder_time", "errors.field_invalid"),
        (prefs(reminder_time="7:30"), "reminder_time", "errors.field_invalid"),
        (prefs(reminder_time="18:00:00"), "reminder_time", "errors.field_invalid"),
        (prefs(reminder_time=None), "reminder_time", "errors.field_invalid"),
        (prefs(enabled="true"), "enabled", "errors.field_invalid"),
        (prefs(workout_reminders=1), "workout_reminders", "errors.field_invalid"),
        (prefs(saved=True), "saved", "errors.field_invalid"),  # only in answers
    ],
    ids=[
        "unknown field",
        "missing type",
        "hour 24",
        "one-digit hour",
        "seconds",
        "null time",
        "string bool",
        "number bool",
        "saved in a body",
    ],
)
async def test_put_refuses_a_bad_document(api: Api, body: dict[str, Any], field: str, key: str) -> None:
    headers = await signed_in(api)

    response = await api.client.put(URL, headers=headers, json=body)

    assert response.status_code == 422
    assert response.json()["error"]["fields"][field]["key"] == key
    assert await saved_rows(api) == 0


async def test_account_deletion_removes_only_that_persons_preferences(api: Api) -> None:
    leaving = await signed_in(api)
    staying = await signed_in(api, "other@example.com")
    await api.client.put(URL, headers=leaving, json=prefs())
    await api.client.put(URL, headers=staying, json=prefs(reminder_time="09:15"))

    async with api.db() as session:
        # The FK cascades (phase 10 deletes accounts this way).
        await session.execute(delete(User).where(User.email == "asha@example.com"))
        await session.commit()

    assert await saved_rows(api) == 1
    assert (await api.client.get(URL, headers=staying)).json() == saved(prefs(reminder_time="09:15"))
