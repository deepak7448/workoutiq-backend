"""Activity (API.md §9; DECISIONS D-8 option A): day totals and sessions stored only while the person's switch
is on and only for allowed types, never duplicated, "no data" kept apart from 0, summaries by local day, and
never another person's."""

import asyncio
import json
import uuid
from datetime import date
from typing import Any

import pytest
from sqlalchemy import func, select, update

from app.models.activity import ActivityDailySummary, ActivityGoal, ActivitySession, ConnectedHealthSource
from app.models.auth import UserSettings
from app.models.configuration import ConfigKey
from app.repositories import activity, users
from app.schemas.me import SettingsUpdate
from app.services import rate_limit
from app.services.activity import ActivityService
from app.services.meta import MetaService
from app.services.users import UsersService
from tests.conftest import Api
from tests.fakes import MemoryStorage
from tests.helpers import (
    activity_ready,
    activity_session,
    connect_health,
    day_total,
    error_code,
    import_body,
    put_import,
    save_activity_to_account,
    signed_in,
    sync_activity,
    values,
)
from tests.integration.test_heart_rate import my_id, wait_until_blocked_on

pytestmark = pytest.mark.integration

STEPS = day_total("2026-12-08", "steps", 8432, "count")
WALK = activity_session("hc-walk-1", "2026-12-08T07:10:00+05:30")
IN_FLIGHT_ROW = {"day": date(2026, 12, 8), "metric": "steps", "value": 1, "source_platform": "health_connect"}


async def count(api: Api, model: type[Any]) -> int:
    async with api.db() as session:
        return await session.scalar(select(func.count()).select_from(model)) or 0


async def daily(api: Api, headers: dict[str, str], day: str) -> dict[str, Any]:
    response = await api.client.get(f"/api/v1/activity/daily-summary?day={day}", headers=headers)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def weekly(api: Api, headers: dict[str, str], week_start: str) -> dict[str, Any]:
    response = await api.client.get(
        f"/api/v1/activity/weekly-summary?week_start={week_start}", headers=headers
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def set_goal(api: Api, headers: dict[str, str], **body: Any) -> Any:
    goal = {"metric": "steps", "period": "daily", "target": 8000} | body
    return await api.client.post("/api/v1/activity/goals", json=goal, headers=headers)


# --- the switch (D-8 option A) ---


async def test_uploads_and_connections_are_refused_while_the_switch_is_off(api: Api) -> None:
    headers = await signed_in(api)

    upload = await sync_activity(api.client, headers, [STEPS], [WALK])
    connection = await connect_health(api.client, headers)

    assert [upload.status_code, connection.status_code] == [422, 422]
    assert {error_code(upload), error_code(connection)} == {"activity_sync_off"}
    me = (await api.client.get("/api/v1/me", headers=headers)).json()
    assert me["settings"]["activity_to_account"] is False
    assert await count(api, ActivityDailySummary) + await count(api, ConnectedHealthSource) == 0


async def activity_consents(api: Api, headers: dict[str, str]) -> list[dict[str, Any]]:
    response = await api.client.get("/api/v1/me/consents", headers=headers)
    return [row for row in response.json()["items"] if row["kind"] == "activity"]


async def test_the_switch_gives_and_withdraws_the_activity_consent(api: Api) -> None:
    headers = await signed_in(api)

    on = await save_activity_to_account(api.client, headers)
    given = await activity_consents(api, headers)
    await save_activity_to_account(api.client, headers)  # already on: no second consent
    assert await activity_consents(api, headers) == given
    await save_activity_to_account(api.client, headers, on=False)
    withdrawn = await activity_consents(api, headers)

    assert on.json()["activity_to_account"] is True
    assert [(row["version"], row["withdrawn_at"]) for row in given] == [("v1", None)]
    assert withdrawn[0]["withdrawn_at"] is not None
    # The heart-rate switch is a separate choice.
    response = await api.client.get("/api/v1/me/consents", headers=headers)
    assert {row["kind"] for row in response.json()["items"]} == {"terms", "privacy_notice", "activity"}


async def test_switching_off_deletes_everything_but_the_goals(api: Api) -> None:
    headers = await activity_ready(api)
    await sync_activity(api.client, headers, [STEPS], [WALK])
    await set_goal(api, headers)

    await save_activity_to_account(api.client, headers, on=False)
    again = await sync_activity(api.client, headers, [STEPS])

    assert error_code(again) == "activity_sync_off"
    for model in (ActivityDailySummary, ActivitySession, ConnectedHealthSource):
        assert await count(api, model) == 0, model
    goals = (await api.client.get("/api/v1/activity/goals", headers=headers)).json()["items"]
    assert [goal["target"] for goal in goals] == [8000]


async def test_the_activity_consent_cannot_be_posted(api: Api) -> None:
    headers = await signed_in(api)

    response = await api.client.post(
        "/api/v1/me/consents", json={"kind": "activity", "version": "v1"}, headers=headers
    )

    assert response.status_code == 422


async def test_an_upload_in_flight_finishes_before_the_switch_goes_off(api: Api) -> None:
    headers = await activity_ready(api)
    user_id = uuid.UUID(await my_id(api, headers))

    async with api.db() as upload, api.db() as settings:
        assert await users.switch_is_on(upload, user_id, UserSettings.activity_to_account)
        switch_off = asyncio.create_task(
            UsersService(settings, MemoryStorage()).update_settings(
                user_id, SettingsUpdate(activity_to_account=False)
            )
        )
        await wait_until_blocked_on(api)
        waited = not switch_off.done()
        await activity.upsert_days(upload, [IN_FLIGHT_ROW | {"user_id": user_id}])
        await upload.commit()
        await switch_off

    assert waited
    assert await count(api, ActivityDailySummary) == 0


# --- sync: repeats, edits, granted types ---


async def test_the_same_days_and_sessions_twice_are_stored_once(api: Api) -> None:
    headers = await activity_ready(api)
    days = [STEPS, day_total("2026-12-08", "distance", 6.1, "km")]
    sessions = [WALK, activity_session("hc-run-1", "2026-12-09T18:00:00+05:30", type="running")]

    first = await sync_activity(api.client, headers, days, sessions)
    second = await sync_activity(api.client, headers, days, sessions)

    assert first.json() == {"accepted": 4, "unchanged": 0, "deleted": 0, "rejected": []}
    assert second.json() == {"accepted": 0, "unchanged": 4, "deleted": 0, "rejected": []}
    assert (await count(api, ActivityDailySummary), await count(api, ActivitySession)) == (2, 2)


async def test_an_edited_day_or_session_replaces_the_stored_one(api: Api) -> None:
    headers = await activity_ready(api)
    await sync_activity(api.client, headers, [STEPS], [WALK])

    edited = await sync_activity(
        api.client, headers, [STEPS | {"value": 9000}], [WALK | {"duration_s": 2400, "distance_m": None}]
    )

    assert edited.json()["accepted"] == 2
    assert (await daily(api, headers, "2026-12-08"))["steps"] == 9000
    listed = (await api.client.get("/api/v1/activity/sessions", headers=headers)).json()["items"]
    assert [(row["duration_s"], row["distance_m"]) for row in listed] == [(2400, None)]


async def test_a_row_repeated_in_one_body_keeps_the_last(api: Api) -> None:
    headers = await activity_ready(api)

    response = await sync_activity(
        api.client, headers, [STEPS, STEPS | {"value": 9100}], [WALK, WALK | {"duration_s": 60}]
    )

    assert response.json() == {"accepted": 2, "unchanged": 2, "deleted": 0, "rejected": []}
    assert (await daily(api, headers, "2026-12-08"))["steps"] == 9100


async def test_a_metric_the_person_did_not_allow_is_rejected_and_the_rest_stored(api: Api) -> None:
    headers = await signed_in(api)
    await save_activity_to_account(api.client, headers)
    await connect_health(api.client, headers, ["steps_read"])
    sleep = day_total("2026-12-08", "sleep_duration", 7.5, "h")

    response = await sync_activity(api.client, headers, [sleep, STEPS], [WALK])

    assert response.status_code == 200
    assert response.json() == {
        "accepted": 1,
        "unchanged": 0,
        "deleted": 0,
        "rejected": [
            {"kind": "day", "index": 0, "code": "not_granted"},
            {"kind": "session", "index": 0, "code": "not_granted"},
        ],
    }
    summary = await daily(api, headers, "2026-12-08")
    assert (summary["steps"], summary["sleep_minutes"], summary["session_count"]) == (8432, None, None)


async def test_nothing_is_accepted_from_a_platform_that_is_not_connected(api: Api) -> None:
    headers = await activity_ready(api)  # Health Connect only

    response = await sync_activity(api.client, headers, [STEPS], [WALK], platform="healthkit")

    assert response.json()["accepted"] == 0
    assert [row["code"] for row in response.json()["rejected"]] == ["not_granted"] * 2


async def test_the_connection_shows_what_was_allowed_and_the_last_sync(api: Api) -> None:
    headers = await activity_ready(api)
    before = (await api.client.get("/api/v1/activity/sync/status", headers=headers)).json()
    await sync_activity(api.client, headers, [STEPS])
    replaced = await connect_health(api.client, headers, ["steps_read", "steps_read", "distance_read"])
    after = (await api.client.get("/api/v1/activity/sync/status", headers=headers)).json()
    listed = (await api.client.get("/api/v1/health-connections", headers=headers)).json()["items"]

    assert before["platforms"][0]["last_sync_at"] is None
    assert replaced.json()["granted_types"] == ["distance_read", "steps_read"]
    assert after["platforms"] == listed
    assert listed[0]["status"] == "connected"
    assert listed[0]["last_sync_at"] is not None


# --- "no data" is null, never 0; units ---


async def test_no_data_is_null_and_a_real_zero_stays_zero(api: Api) -> None:
    headers = await activity_ready(api)
    await sync_activity(api.client, headers, [day_total("2026-12-08", "steps", 0, "count")])

    with_zero = await daily(api, headers, "2026-12-08")
    empty = await daily(api, headers, "2026-12-09")

    assert with_zero == {
        "day": "2026-12-08",
        "steps": 0,
        "distance_m": None,
        "active_energy_kcal": None,
        "active_minutes": None,
        "sleep_minutes": None,
        "session_count": None,
        "session_minutes": None,
        "sources": ["health_connect"],
    }
    assert {key for key, value in empty.items() if value not in (None, [])} == {"day"}


@pytest.mark.parametrize(
    ("metric", "value", "unit", "field", "stored"),
    [
        ("distance", 6.1, "km", "distance_m", 6100),
        ("distance", 1, "mi", "distance_m", 1609.34),
        ("distance", 812.25, "m", "distance_m", 812.25),
        ("active_energy", 4184, "kJ", "active_energy_kcal", 1000),
        ("active_energy", 350.5, "kcal", "active_energy_kcal", 350.5),
        ("exercise_duration", 2700, "s", "active_minutes", 45),
        ("exercise_duration", 90, "s", "active_minutes", 1.5),
        ("sleep_duration", 7.5, "h", "sleep_minutes", 450),
        ("sleep_duration", 431, "min", "sleep_minutes", 431),
    ],
)
async def test_units_are_converted_to_the_stored_unit(
    api: Api, metric: str, value: float, unit: str, field: str, stored: float
) -> None:
    headers = await activity_ready(api)

    await sync_activity(api.client, headers, [day_total("2026-12-08", metric, value, unit)])

    assert (await daily(api, headers, "2026-12-08"))[field] == stored


# --- bounds ---

FAR_FUTURE = "2099-12-31"
OUT_OF_RANGE_DAYS = [
    day_total("2026-12-08", "steps", 200_001, "count"),
    day_total("2026-12-08", "steps", 10.5, "count"),
    day_total("2026-12-08", "steps", -1, "count"),
    day_total("2026-12-08", "steps", 1e30, "count"),
    day_total("2026-12-08", "distance", 500.01, "km"),
    day_total("2026-12-08", "active_energy", 20_001, "kcal"),
    day_total("2026-12-08", "sleep_duration", 24.01, "h"),
    day_total("1999-12-31", "steps", 1, "count"),
    day_total(FAR_FUTURE, "steps", 1, "count"),
]


@pytest.mark.parametrize("row", OUT_OF_RANGE_DAYS)
async def test_a_day_out_of_range_is_rejected_alone(api: Api, row: dict[str, Any]) -> None:
    """User decision 2026-12-10: the bad row is rejected by index; the good one next to it is stored."""
    headers = await activity_ready(api)

    response = await sync_activity(api.client, headers, [row, STEPS])

    assert response.status_code == 200
    assert response.json() == {
        "accepted": 1,
        "unchanged": 0,
        "deleted": 0,
        "rejected": [{"kind": "day", "index": 0, "code": "out_of_range"}],
    }
    assert (await daily(api, headers, "2026-12-08"))["steps"] == 8432


@pytest.mark.parametrize(
    ("row", "field"),
    [
        (day_total("2026-12-08", "steps", 100, "km"), "days[0].unit"),
        (day_total("2026-12-08", "heart_rate", 60, "count"), "days[0].metric"),
        (day_total("2026-12-08", "steps", "NaN", "count"), "days[0].value"),
        (day_total("2026-12-08", "steps", "many", "count"), "days[0].value"),
        (day_total("8 Dec", "steps", 1, "count"), "days[0].day"),
    ],
)
async def test_a_malformed_day_is_422(api: Api, row: dict[str, Any], field: str) -> None:
    headers = await activity_ready(api)

    response = await sync_activity(api.client, headers, [row, STEPS])

    assert response.status_code == 422
    assert list(response.json()["error"]["fields"]) == [field]
    assert await count(api, ActivityDailySummary) == 0


async def test_a_full_day_is_accepted(api: Api) -> None:
    headers = await activity_ready(api)
    days = [
        day_total("2026-12-08", "steps", 200_000, "count"),
        day_total("2026-12-08", "distance", 500, "km"),
        day_total("2026-12-08", "active_energy", 20_000, "kcal"),
        day_total("2026-12-08", "exercise_duration", 24, "h"),
        day_total("2026-12-08", "sleep_duration", 1440, "min"),
    ]

    response = await sync_activity(api.client, headers, days)

    assert response.json()["accepted"] == 5


@pytest.mark.parametrize(
    "changes",
    [
        {"duration_s": 0},
        {"duration_s": 86_401},
        {"started_at": "2101-01-01T00:00:00Z"},
        {"started_at": "1999-12-31T23:00:00Z"},
        {"started_at": "2099-01-01T00:00:00Z"},  # far future
        {"distance_m": 500_000.01},
        {"active_energy_kcal": -1},
        {"active_energy_kcal": 1e30},
    ],
)
async def test_a_session_out_of_range_is_rejected_alone(api: Api, changes: dict[str, Any]) -> None:
    headers = await activity_ready(api)

    response = await sync_activity(
        api.client, headers, sessions=[WALK | changes | {"source_record_id": "bad"}, WALK]
    )

    assert response.status_code == 200
    assert response.json()["rejected"] == [{"kind": "session", "index": 0, "code": "out_of_range"}]
    assert await count(api, ActivitySession) == 1


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"duration_s": "long"}, "sessions[0].duration_s"),
        ({"source_record_id": "two words"}, "sessions[0].source_record_id"),
        ({"source_record_id": "x" * 256}, "sessions[0].source_record_id"),
        ({"type": "strength_training"}, "sessions[0].type"),
        ({"started_at": "2026-12-08T07:10:00"}, "sessions[0].started_at"),  # no offset
        ({"source_app": "app\x00"}, "sessions[0].source_app"),
    ],
)
async def test_a_malformed_session_is_422(api: Api, changes: dict[str, Any], field: str) -> None:
    headers = await activity_ready(api)

    response = await sync_activity(api.client, headers, sessions=[WALK | changes])

    assert response.status_code == 422
    assert list(response.json()["error"]["fields"]) == [field]


async def test_too_many_rows_in_one_body_is_422(api: Api) -> None:
    headers = await activity_ready(api)
    days = [STEPS] * 1001
    sessions = [WALK] * 201

    too_many_days = await sync_activity(api.client, headers, days)
    too_many_sessions = await sync_activity(api.client, headers, sessions=sessions)

    assert list(too_many_days.json()["error"]["fields"]) == ["days"]
    assert list(too_many_sessions.json()["error"]["fields"]) == ["sessions"]


@pytest.mark.parametrize(
    "query",
    [
        "daily-summary?day=1999-12-31",
        "daily-summary?day=2100-01-01",
        "weekly-summary?week_start=9999-12-31",
        "monthly-summary?month=2026-13",
        "monthly-summary?month=1999-12",
        "sessions?type=swimming",
    ],
)
async def test_a_bad_read_parameter_is_422(api: Api, query: str) -> None:
    headers = await signed_in(api)

    response = await api.client.get(f"/api/v1/activity/{query}", headers=headers)

    assert response.status_code == 422


# --- summaries: local days, imports, weeks and months ---


async def test_an_imported_strength_workout_is_not_counted_twice(api: Api) -> None:
    headers = await activity_ready(api)
    record_id = "hc-strength-1"
    await put_import(api.client, headers, record_id, import_body(started_at="2026-12-08T19:20:00+05:30"))
    same_record = activity_session(record_id, "2026-12-08T19:20:00+05:30", type="other", duration_s=2460)
    # The platform's exercise time already holds the strength workout once.
    await sync_activity(
        api.client, headers, [day_total("2026-12-08", "exercise_duration", 71, "min")], [WALK, same_record]
    )

    summary = await daily(api, headers, "2026-12-08")
    week = await weekly(api, headers, "2026-12-07")

    assert (summary["session_count"], summary["session_minutes"], summary["active_minutes"]) == (1, 30, 71)
    assert (week["totals"]["session_count"], week["totals"]["active_minutes"]) == (1, 71)
    # It is still the person's session; only the summaries leave it out.
    listed = (await api.client.get("/api/v1/activity/sessions", headers=headers)).json()["items"]
    assert len(listed) == 2


# The same four moments, each sent by an IST phone (+05:30) and a UTC phone: (UTC, IST) spellings.
MOMENTS = [
    ("2026-11-29T18:45:00Z", "2026-11-30T00:15:00+05:30"),  # UTC Sun 29 (out); IST Mon 30 (in)
    ("2026-11-30T00:00:00Z", "2026-11-30T05:30:00+05:30"),  # Mon 30 in both
    ("2026-12-06T18:00:00Z", "2026-12-06T23:30:00+05:30"),  # Sun 6 in both
    ("2026-12-06T19:00:00Z", "2026-12-07T00:30:00+05:30"),  # UTC Sun 6 (in); IST Mon 7 (out)
]


async def test_the_weekly_summary_uses_the_persons_local_days(api: Api) -> None:
    """Week of Mon 30 November to Sun 6 December 2026: a session's day comes from the offset it was sent
    with, so the same moments fall on different days for an IST and a UTC person."""
    ist = await activity_ready(api, "asha@example.com")
    utc = await activity_ready(api, "ravi@example.com")
    days = [day_total(day, "steps", 1000, "count") for day in ("2026-11-29", "2026-11-30", "2026-12-06")]
    for headers, column in ((utc, 0), (ist, 1)):
        sessions = [activity_session(f"hc-{n}", moment[column]) for n, moment in enumerate(MOMENTS)]
        await sync_activity(api.client, headers, days, sessions)

    for headers, expected in (
        (ist, {"2026-11-30": 2, "2026-12-06": 1}),
        (utc, {"2026-11-30": 1, "2026-12-06": 2}),
    ):
        week = await weekly(api, headers, "2026-11-30")
        assert (week["first_day"], week["last_day"]) == ("2026-11-30", "2026-12-06")
        assert [day["day"] for day in week["days"]][1:3] == ["2026-12-01", "2026-12-02"]
        assert {day["day"]: day["session_count"] for day in week["days"] if day["session_count"]} == expected
        assert week["totals"]["session_count"] == 3
        assert week["totals"]["session_minutes"] == 90
        assert week["totals"]["steps"] == 2000  # the day totals are already the phone's local days
        assert week["totals"]["distance_m"] is None


async def test_the_monthly_summary_has_every_day_of_the_month(api: Api) -> None:
    headers = await activity_ready(api)
    days = [day_total("2024-02-29", "steps", 500, "count"), day_total("2024-03-01", "steps", 700, "count")]
    await sync_activity(api.client, headers, days)

    response = await api.client.get("/api/v1/activity/monthly-summary?month=2024-02", headers=headers)  # leap

    month = response.json()
    assert len(month["days"]) == 29
    assert (month["first_day"], month["last_day"]) == ("2024-02-01", "2024-02-29")
    assert (month["days"][-1]["steps"], month["totals"]["steps"]) == (500, 500)


# --- disconnect and delete ---


async def test_disconnect_with_delete_data_removes_everything_but_the_goals(api: Api) -> None:
    headers = await activity_ready(api)
    await sync_activity(api.client, headers, [STEPS], [WALK])
    await set_goal(api, headers)
    source_id = (await api.client.get("/api/v1/health-connections", headers=headers)).json()["items"][0]["id"]

    response = await api.client.delete(
        f"/api/v1/health-connections/{source_id}?delete_data=true", headers=headers
    )

    assert response.status_code == 204
    for model in (ActivityDailySummary, ActivitySession, ConnectedHealthSource):
        assert await count(api, model) == 0, model
    assert await count(api, ActivityGoal) == 1


async def test_disconnect_without_delete_data_keeps_the_data_and_accepts_nothing_more(api: Api) -> None:
    headers = await activity_ready(api)
    await sync_activity(api.client, headers, [STEPS], [WALK])
    source_id = (await api.client.get("/api/v1/health-connections", headers=headers)).json()["items"][0]["id"]

    await api.client.delete(f"/api/v1/health-connections/{source_id}", headers=headers)
    later = await sync_activity(api.client, headers, [STEPS | {"value": 1}])
    listed = (await api.client.get("/api/v1/health-connections", headers=headers)).json()["items"]

    assert (listed[0]["status"], listed[0]["granted_types"]) == ("disconnected", [])
    assert later.json()["rejected"] == [{"kind": "day", "index": 0, "code": "not_granted"}]
    assert (await daily(api, headers, "2026-12-08"))["steps"] == 8432


async def test_deleting_imported_data_keeps_goals_and_connections(api: Api) -> None:
    headers = await activity_ready(api)
    await sync_activity(api.client, headers, [STEPS], [WALK])
    await set_goal(api, headers)

    responses = [await api.client.delete("/api/v1/activity/imported-data", headers=headers) for _ in range(2)]

    assert [response.status_code for response in responses] == [204, 204]
    assert await count(api, ActivityDailySummary) + await count(api, ActivitySession) == 0
    assert (await count(api, ActivityGoal), await count(api, ConnectedHealthSource)) == (1, 1)


# --- goals ---


async def test_a_goal_is_created_then_replaced_not_duplicated(api: Api) -> None:
    headers = await signed_in(api)  # goals are settings: no switch needed

    created = await set_goal(api, headers)
    replaced = await set_goal(api, headers, target=10_000)
    weekly_goal = await set_goal(api, headers, period="weekly", target=70_000)

    assert (created.status_code, replaced.status_code, weekly_goal.status_code) == (201, 200, 201)
    assert replaced.json()["id"] == created.json()["id"]
    goals = (await api.client.get("/api/v1/activity/goals", headers=headers)).json()["items"]
    assert sorted((goal["period"], goal["target"]) for goal in goals) == [
        ("daily", 10_000),
        ("weekly", 70_000),
    ]


async def test_a_goal_can_be_changed_and_turned_off_and_on(api: Api) -> None:
    headers = await signed_in(api)
    old = (await set_goal(api, headers)).json()
    url = f"/api/v1/activity/goals/{old['id']}"

    changed = await api.client.patch(url, json={"target": 9000}, headers=headers)
    off = await api.client.patch(url, json={"active": False}, headers=headers)
    new = await set_goal(api, headers, target=12_000)
    back_on = await api.client.patch(url, json={"active": True}, headers=headers)

    assert changed.json()["target"] == 9000
    assert off.json()["active"] is False
    assert new.status_code == 201
    assert back_on.status_code == 409
    assert error_code(back_on) == "conflict"


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"metric": "steps", "period": "daily", "target": 200_001}, "target"),
        ({"metric": "active_minutes", "period": "weekly", "target": 10_081}, "target"),
        ({"metric": "steps", "period": "daily", "target": 0}, "target"),
        ({"metric": "calories", "period": "daily", "target": 10}, "metric"),
        ({"metric": "steps", "period": "monthly", "target": 10}, "period"),
    ],
)
async def test_a_goal_out_of_bounds_is_422(api: Api, body: dict[str, Any], field: str) -> None:
    headers = await signed_in(api)

    response = await api.client.post("/api/v1/activity/goals", json=body, headers=headers)

    assert response.status_code == 422
    assert list(response.json()["error"]["fields"]) == [field]


async def test_a_goal_change_over_the_limit_is_422_with_the_limit(api: Api) -> None:
    headers = await signed_in(api)
    goal = (await set_goal(api, headers, metric="active_minutes", target=60)).json()

    response = await api.client.patch(
        f"/api/v1/activity/goals/{goal['id']}", json={"target": 1441}, headers=headers
    )

    assert response.json()["error"]["fields"] == {
        "target": {"key": "errors.too_large", "params": {"max": 1440}}
    }


# --- another person's (owner-only) ---


async def test_another_person_never_sees_or_touches_your_activity(api: Api) -> None:
    ravi = await activity_ready(api, "ravi@example.com")
    asha = await activity_ready(api, "asha@example.com")
    # Ravi's rows go in first, so a read without the owner filter would find his.
    await sync_activity(api.client, ravi, [STEPS | {"value": 111}], [WALK])
    await set_goal(api, ravi, target=5000)
    await sync_activity(api.client, asha, [STEPS], [WALK])
    asha_goal = (await set_goal(api, asha)).json()
    asha_source = (await api.client.get("/api/v1/health-connections", headers=asha)).json()["items"][0]

    patch = await api.client.patch(
        f"/api/v1/activity/goals/{asha_goal['id']}", json={"target": 1}, headers=ravi
    )
    disconnect = await api.client.delete(
        f"/api/v1/health-connections/{asha_source['id']}?delete_data=true", headers=ravi
    )

    assert error_code(patch) == "not_found"
    assert disconnect.status_code == 204  # sync DELETEs never 404: nothing happens to Asha's
    assert (await daily(api, asha, "2026-12-08"))["steps"] == 8432
    assert (await daily(api, ravi, "2026-12-08"))["steps"] == 111
    goals = (await api.client.get("/api/v1/activity/goals", headers=asha)).json()["items"]
    assert [goal["target"] for goal in goals] == [8000]
    assert len((await api.client.get("/api/v1/activity/sessions", headers=asha)).json()["items"]) == 1
    assert (await api.client.get("/api/v1/health-connections", headers=asha)).json()["items"] == [asha_source]


# --- the session list ---


async def test_the_session_list_pages_newest_first_and_filters(api: Api) -> None:
    headers = await activity_ready(api)
    sessions = [
        activity_session(f"hc-{n}", f"2026-12-0{n}T07:00:00+05:30", type="running" if n % 2 else "walking")
        for n in range(1, 6)
    ]
    await sync_activity(api.client, headers, sessions=sessions)
    url = "/api/v1/activity/sessions"

    first = (await api.client.get(f"{url}?limit=3", headers=headers)).json()
    second = (await api.client.get(f"{url}?limit=3&cursor={first['next_cursor']}", headers=headers)).json()
    running = (await api.client.get(f"{url}?type=running", headers=headers)).json()["items"]
    window = await api.client.get(
        url, params={"from": "2026-12-02T07:00:00+05:30", "to": "2026-12-04T07:00:00+05:30"}, headers=headers
    )

    assert [row["source_record_id"] for row in first["items"] + second["items"]] == [
        f"hc-{n}" for n in range(5, 0, -1)
    ]
    assert second["next_cursor"] is None
    assert first["items"][0]["started_at"] == "2026-12-05T07:00:00+05:30"
    assert [row["source_record_id"] for row in running] == ["hc-5", "hc-3", "hc-1"]
    assert [row["source_record_id"] for row in window.json()["items"]] == ["hc-3", "hc-2"]


# --- the daily health cap ---


async def health_uploads_today(api: Api, user_id: str) -> int:
    return int(await api.app.state.redis.llen(f"rlw:health_day:{user_id}"))


async def test_a_sync_counts_once_toward_the_daily_health_cap_and_refusals_never(api: Api) -> None:
    headers = await signed_in(api)
    user_id = await my_id(api, headers)

    switch_off = await sync_activity(api.client, headers, [STEPS])
    await save_activity_to_account(api.client, headers)
    malformed = await sync_activity(api.client, headers, [STEPS | {"value": "many"}])
    not_connected = await sync_activity(api.client, headers, [STEPS], [WALK])  # every row not_granted
    await connect_health(api.client, headers)
    all_bad = await sync_activity(api.client, headers, [STEPS | {"value": -1}])  # every row out_of_range
    assert await health_uploads_today(api, user_id) == 0
    saved = await sync_activity(api.client, headers, [STEPS] * 5, [WALK] * 5)

    assert (switch_off.status_code, malformed.status_code) == (422, 422)
    assert (not_connected.status_code, all_bad.status_code, saved.status_code) == (200, 200, 200)
    assert await health_uploads_today(api, user_id) == 1


async def test_a_sync_over_the_daily_health_cap_is_429(api: Api) -> None:
    headers = await activity_ready(api)
    user_id = await my_id(api, headers)
    cap = api.app.state.configuration.values[ConfigKey.LIMITS].daily.health_uploads
    for _ in range(cap):
        await rate_limit.retry_after(api.app.state.redis, f"health_day:{user_id}", cap, rate_limit.DAY_S)

    response = await sync_activity(api.client, headers, [STEPS])

    assert response.status_code == 429
    assert await count(api, ActivityDailySummary) == 0


# --- logs (ARCHITECTURE §13: no health values or ids) ---


async def test_a_full_activity_sync_logs_no_values_or_ids(
    api: Api, capsys: pytest.CaptureFixture[str]
) -> None:
    headers = await activity_ready(api)
    record_id = "hc-7f3e-private-walk"
    app_name = "Asha's running app"
    session = activity_session(record_id, "2026-12-08T06:00:00+05:30", duration_s=3187, source_app=app_name)
    await sync_activity(api.client, headers, [day_total("2026-12-08", "steps", 12_345, "count")], [session])
    await sync_activity(api.client, headers, [day_total("2026-12-08", "steps", 54_321, "km")])  # a 422
    await daily(api, headers, "2026-12-08")
    await weekly(api, headers, "2026-12-07")
    goal = (await set_goal(api, headers, target=7777)).json()
    await api.client.patch(f"/api/v1/activity/goals/{goal['id']}", json={"target": 7778}, headers=headers)
    source_id = (await api.client.get("/api/v1/health-connections", headers=headers)).json()["items"][0]["id"]
    await api.client.delete(f"/api/v1/health-connections/{source_id}?delete_data=true", headers=headers)
    await save_activity_to_account(api.client, headers, on=False)

    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    logged = list(values(lines))
    text = json.dumps(lines)

    assert lines
    assert not {12_345, 54_321, 3187, 7777, 7778} & {value for value in logged if isinstance(value, int)}
    for secret in (record_id, app_name, goal["id"], source_id, "12345", "3187"):
        assert secret not in text


# --- deletions made on the phone (user decision 2026-12-10) ---


async def test_a_null_day_deletes_the_stored_total(api: Api) -> None:
    headers = await activity_ready(api)
    distance = day_total("2026-12-08", "distance", 6.1, "km")
    await sync_activity(api.client, headers, [STEPS, distance])

    response = await sync_activity(
        api.client, headers, [STEPS | {"value": None}, STEPS | {"day": "2026-12-01", "value": None}]
    )

    assert response.json() == {"accepted": 0, "unchanged": 1, "deleted": 1, "rejected": []}
    summary = await daily(api, headers, "2026-12-08")
    assert (summary["steps"], summary["distance_m"]) == (None, 6100)


async def test_a_null_day_from_another_platform_leaves_this_one(api: Api) -> None:
    headers = await activity_ready(api)
    await connect_health(api.client, headers, platform="healthkit")
    await sync_activity(api.client, headers, [STEPS])

    response = await sync_activity(api.client, headers, [STEPS | {"value": None}], platform="healthkit")

    assert response.json()["deleted"] == 0
    assert (await daily(api, headers, "2026-12-08"))["steps"] == 8432


async def test_deleted_sessions_are_removed_but_never_another_persons(api: Api) -> None:
    ravi = await activity_ready(api, "ravi@example.com")
    asha = await activity_ready(api, "asha@example.com")
    run = activity_session("hc-run-1", "2026-12-09T18:00:00+05:30", type="running")
    await sync_activity(api.client, asha, sessions=[WALK, run])
    await sync_activity(api.client, ravi, sessions=[activity_session("hc-ravi", "2026-12-09T06:00:00+05:30")])

    mine = await api.client.post(
        "/api/v1/activity/sync",
        json={"platform": "health_connect", "deleted_sessions": ["hc-walk-1", "hc-walk-1", "never-sent"]},
        headers=asha,
    )
    theirs = await api.client.post(
        "/api/v1/activity/sync",
        json={"platform": "health_connect", "deleted_sessions": ["hc-run-1"]},
        headers=ravi,
    )

    assert mine.json() == {"accepted": 0, "unchanged": 2, "deleted": 1, "rejected": []}
    assert theirs.json()["deleted"] == 0
    listed = (await api.client.get("/api/v1/activity/sessions", headers=asha)).json()["items"]
    assert [row["source_record_id"] for row in listed] == ["hc-run-1"]
    assert await count(api, ActivitySession) == 2  # Asha's run and Ravi's own


async def test_too_many_deleted_sessions_is_422(api: Api) -> None:
    headers = await activity_ready(api)

    response = await api.client.post(
        "/api/v1/activity/sync",
        json={"platform": "health_connect", "deleted_sessions": [f"hc-{n}" for n in range(201)]},
        headers=headers,
    )

    assert response.status_code == 422


# --- session numbers: one rounding path (Decimal, half up) ---


async def test_session_numbers_round_half_up_to_cents(api: Api) -> None:
    headers = await activity_ready(api)

    await sync_activity(
        api.client, headers, sessions=[WALK | {"distance_m": 2400.125, "active_energy_kcal": 0.005}]
    )

    stored = (await api.client.get("/api/v1/activity/sessions", headers=headers)).json()["items"][0]
    assert (stored["distance_m"], stored["active_energy_kcal"]) == (2400.13, 0.01)


# --- at most 1,000 new sessions per person per day (user decision 2026-12-10) ---


async def test_new_sessions_over_the_day_limit_refuse_the_sync_and_store_nothing(api: Api) -> None:
    headers = await activity_ready(api)
    user_id = await my_id(api, headers)
    key = f"activity_sessions_day:{user_id}"
    await rate_limit.retry_after(api.app.state.redis, key, 1000, rate_limit.DAY_S, cost=999)
    await sync_activity(api.client, headers, sessions=[WALK])  # the 1,000th

    edit = await sync_activity(api.client, headers, sessions=[WALK | {"duration_s": 60}])  # an update: free
    over = await sync_activity(
        api.client, headers, [STEPS], [activity_session("hc-1001", "2026-12-09T07:00:00Z")]
    )

    assert edit.status_code == 200
    assert over.status_code == 429
    assert error_code(over) == "rate_limited"
    assert int(over.headers["Retry-After"]) > 0
    assert (await count(api, ActivitySession), await count(api, ActivityDailySummary)) == (1, 0)


# --- races ---


async def test_a_disconnect_waits_for_a_sync_in_flight_and_then_deletes_it(api: Api) -> None:
    """Reviewer repro (fix round 1): a sync between its permission read and its commit while the person
    disconnects with delete_data=true must not leave its rows behind."""
    headers = await activity_ready(api)
    user_id = uuid.UUID(await my_id(api, headers))
    source = (await api.client.get("/api/v1/health-connections", headers=headers)).json()["items"][0]

    async with api.db() as upload, api.db() as other:
        assert await users.switch_is_on(upload, user_id, UserSettings.activity_to_account)
        assert "steps_read" in await activity.granted_types(upload, user_id, "health_connect")
        disconnect = asyncio.create_task(
            ActivityService(
                other, api.app.state.redis, MetaService(other, api.app.state.configuration)
            ).disconnect(user_id, uuid.UUID(source["id"]), True)
        )
        await wait_until_blocked_on(api, "connected_health_sources")
        waited = not disconnect.done()
        await activity.upsert_days(upload, [IN_FLIGHT_ROW | {"user_id": user_id}])
        await upload.commit()
        await disconnect

    assert waited
    assert await count(api, ActivityDailySummary) == 0
    assert await count(api, ConnectedHealthSource) == 0


async def test_parallel_syncs_from_one_phone_all_succeed(api: Api) -> None:
    """Each sync locks its connection row and then updates it (last_sync_at): with share locks, two of them
    deadlock (a 503). Seen in the fix-round smoke."""
    headers = await activity_ready(api)
    bodies = [
        sync_activity(
            api.client, headers, [STEPS | {"day": f"2026-12-0{n}"}], [WALK | {"source_record_id": f"w{n}"}]
        )
        for n in range(1, 7)
    ]

    answers = await asyncio.gather(*bodies)

    assert [answer.status_code for answer in answers] == [200] * 6
    assert await count(api, ActivitySession) == 6


async def test_switch_changes_wait_for_each_other(api: Api) -> None:
    """A switch change locks the settings row before reading it, so a concurrent off and on act one after the
    other on the real value: the "on" sees the "off" and records its consent again (never: switch on, consent
    withdrawn)."""
    headers = await activity_ready(api)
    user_id = uuid.UUID(await my_id(api, headers))

    async with api.db() as holder, api.db() as other:
        # An "off" in flight: the row is updated and locked, not yet committed.
        await holder.execute(
            update(UserSettings).where(UserSettings.user_id == user_id).values(activity_to_account=False)
        )
        turn_on = asyncio.create_task(
            UsersService(other, MemoryStorage()).update_settings(
                user_id, SettingsUpdate(activity_to_account=True)
            )
        )
        await wait_until_blocked_on(api)
        await holder.commit()
        settings = await turn_on

    assert settings.activity_to_account is True
    consents = (await api.client.get("/api/v1/me/consents", headers=headers)).json()["items"]
    activity_consents = [row for row in consents if row["kind"] == "activity"]
    assert len(activity_consents) == 2  # the first "on", and this one after the "off"
