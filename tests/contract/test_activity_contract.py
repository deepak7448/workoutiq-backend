"""The Activity tab's sync as API.md §9 "Flutter contract" describes it (the tab isn't built yet, so the body
is built here the way the `health` plugin gives values: steps COUNT, distance METER, energy KILOCALORIE, sleep
and exercise time MINUTE). The answers stay inside what the phone maps: 200, 401, 413, 422, 429, 5xx."""

import json
import re
from datetime import date, timedelta
from typing import Any, get_args

import pytest

from app.schemas.activity import GrantedType, SessionType
from app.schemas.imports import Platform
from tests.conftest import Api
from tests.contract.test_error_bodies import assert_error
from tests.contract.test_imports_heart_rate import route_shape
from tests.contract.test_sync_contract import MOBILE, SYNC_API_DART
from tests.helpers import (
    activity_ready,
    activity_session,
    day_total,
    save_activity_to_account,
    signed_in,
    sync_activity,
)
from tests.integration.test_auth import suspend

pytestmark = pytest.mark.contract

FIRST_DAY = date(2026, 11, 1)
HEALTH_PLUGIN_UNITS = {
    "steps": "count",
    "distance": "m",
    "active_energy": "kcal",
    "exercise_duration": "min",
    "sleep_duration": "min",
}


def first_sync(days: int = 30) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """A month of day totals (sleep missing on weekends: left out, never 0) and a walk every other day."""
    totals, sessions = [], []
    for n in range(days):
        day = FIRST_DAY + timedelta(days=n)
        for metric, unit in HEALTH_PLUGIN_UNITS.items():
            if metric == "sleep_duration" and day.weekday() >= 5:
                continue
            totals.append(day_total(day.isoformat(), metric, 100 + n, unit))
        if n % 2 == 0:
            sessions.append(activity_session(f"hc-walk-{n}", f"{day.isoformat()}T07:00:00+05:30"))
    return totals, sessions


async def test_a_first_month_syncs_and_a_repeat_changes_nothing(api: Api) -> None:
    headers = await activity_ready(api)
    totals, sessions = first_sync()

    first = await sync_activity(api.client, headers, totals, sessions)
    repeat = await sync_activity(api.client, headers, totals, sessions)

    assert first.status_code == repeat.status_code == 200
    sent = len(totals) + len(sessions)
    assert first.json() == {"accepted": sent, "unchanged": 0, "deleted": 0, "rejected": []}
    assert repeat.json() == {"accepted": 0, "unchanged": sent, "deleted": 0, "rejected": []}
    month = (await api.client.get("/api/v1/activity/monthly-summary?month=2026-11", headers=headers)).json()
    saturday = month["days"][0]  # 1 November 2026
    assert (saturday["steps"], saturday["sleep_minutes"], saturday["session_count"]) == (100, None, 1)


async def test_the_largest_batch_fits_the_body_limit_and_a_bigger_body_is_413(api: Api) -> None:
    headers = await activity_ready(api)
    long_ago = [
        day_total((FIRST_DAY - timedelta(days=n)).isoformat(), "steps", n, "count") for n in range(1000)
    ]
    walks = [
        activity_session(f"hc-{n:0>200}", "2026-11-01T07:00:00+05:30", source_app="a" * 120)
        for n in range(200)
    ]

    largest = await sync_activity(api.client, headers, long_ago, walks)
    too_big = await api.client.post(
        "/api/v1/activity/sync",
        content=b'{"platform": "health_connect", "days": [], "pad": "' + b"x" * 1_000_001 + b'"}',
        headers=headers | {"Content-Type": "application/json"},
    )

    assert largest.status_code == 200
    assert largest.json()["accepted"] == 1200
    assert too_big.status_code == 413
    assert too_big.json()["error"]["code"] == "payload_too_large"


async def test_every_answer_is_one_the_phone_maps(api: Api) -> None:
    headers = await signed_in(api)
    totals, sessions = first_sync(2)

    switch_off = await sync_activity(api.client, headers, totals, sessions)
    signed_out = await api.client.post("/api/v1/activity/sync", json={"platform": "healthkit"})
    invalid = await sync_activity(api.client, headers, [totals[0] | {"unit": "furlong"}])

    assert (switch_off.status_code, switch_off.json()["error"]["code"]) == (422, "activity_sync_off")
    assert signed_out.status_code == 401
    assert invalid.status_code == 422


async def test_null_stays_null_and_zero_stays_zero(api: Api) -> None:
    """Activity spec §12: missing data is never shown as 0. The session keeps the offset `_iso` writes."""
    headers = await activity_ready(api)
    walk = activity_session("hc-walk", "2026-11-02T23:30:00+05:30", distance_m=None, active_energy_kcal=None)

    await sync_activity(api.client, headers, [day_total("2026-11-02", "steps", 0, "count")], [walk])

    day = (await api.client.get("/api/v1/activity/daily-summary?day=2026-11-02", headers=headers)).json()
    stored = (await api.client.get("/api/v1/activity/sessions", headers=headers)).json()["items"][0]
    assert (day["steps"], day["distance_m"], day["session_count"]) == (0, None, 1)
    assert {key: stored[key] for key in walk} == walk | {"source_record_id": "hc-walk"}


async def test_a_sync_route_never_answers_404_or_409(api: Api) -> None:
    """Not connected yet, or a row the person didn't allow: 200 with the row in `rejected`, never 404."""
    headers = await signed_in(api)
    await save_activity_to_account(api.client, headers)
    totals, sessions = first_sync(1)

    response = await sync_activity(api.client, headers, totals, sessions)

    assert response.status_code == 200
    assert {row["code"] for row in response.json()["rejected"]} == {"not_granted"}
    assert len(response.json()["rejected"]) == len(totals) + len(sessions)


async def test_a_bad_row_is_rejected_by_index_and_the_rest_is_stored(api: Api) -> None:
    """User decision 2026-12-10: a value no day can hold is rejected on its own (`out_of_range`), so one bad
    row never blocks the rest; a malformed body is still 422."""
    headers = await activity_ready(api)
    half_step = day_total("2026-11-02", "steps", 0.5, "count")

    response = await sync_activity(
        api.client, headers, [day_total("2026-11-01", "steps", 10, "count"), half_step]
    )
    malformed = await sync_activity(api.client, headers, [day_total("2026-11-01", "steps", "ten", "count")])

    assert response.status_code == 200
    assert response.json()["rejected"] == [{"kind": "day", "index": 1, "code": "out_of_range"}]
    assert response.json()["accepted"] == 1
    assert_error(malformed, 422, "validation_failed")
    assert list(malformed.json()["error"]["fields"]) == ["days[0].value"]


async def test_a_repeated_disconnect_is_204(api: Api) -> None:
    headers = await activity_ready(api)
    source_id = (await api.client.get("/api/v1/health-connections", headers=headers)).json()["items"][0]["id"]
    path = f"/api/v1/health-connections/{source_id}?delete_data=true"

    answers = [(await api.client.delete(path, headers=headers)).status_code for _ in range(2)]

    assert answers == [204, 204]


async def test_suspended_is_403_account_suspended(api: Api) -> None:
    headers = await activity_ready(api)
    await suspend(api, "asha@example.com")

    assert_error(await sync_activity(api.client, headers, first_sync(1)[0]), 403, "account_suspended")


# --- what the phone already has (wearables.json, sync_api.dart) against what the server takes ---

WEARABLES = json.loads((MOBILE / "assets" / "data" / "wearables.json").read_text())
PHONE_TYPE_IDS = {row["id"] for row in WEARABLES["data_types"]}
# Strength training is an import (C9), never an activity session (API.md §9).
PHONE_SESSION_TYPES = {row["id"] for row in WEARABLES["workout_types"]} - {"strength_training"}


def test_the_server_takes_every_id_the_phone_has() -> None:
    assert {row["id"] for row in WEARABLES["platforms"]} == set(get_args(Platform))
    assert set(get_args(GrantedType)) >= PHONE_TYPE_IDS
    assert set(get_args(SessionType)) >= PHONE_SESSION_TYPES


@pytest.mark.xfail(
    strict=True,
    reason="DRIFT: wearables.json data_types has no steps_read, distance_read, active_energy_read, "
    "exercise_duration_read or sleep_read, so the phone can't ask for them or send them in granted_types "
    "(content-curator, then flutter-engineer: health_source.dart _of maps any unknown id to WORKOUT read)",
)
def test_the_phone_can_ask_for_every_activity_type() -> None:
    assert set(get_args(GrantedType)) <= PHONE_TYPE_IDS


@pytest.mark.xfail(
    strict=True,
    reason="DRIFT: wearables.json workout_types has no running or cycling, so WearablesService.typeOf "
    "(wearables_service.dart:254) files runs and rides as `other` (content-curator, then flutter-engineer)",
)
def test_the_phone_knows_every_session_type() -> None:
    assert set(get_args(SessionType)) <= PHONE_SESSION_TYPES


# PUT /v1/me/settings (the switch) is C8, checked in test_imports_heart_rate.py.
ACTIVITY_CALLS = ["PUT /v1/health-connections/{platform}", "POST /v1/activity/sync"]
# The calls listed at the top of sync_api.dart (what HttpSyncApi will send), POST included.
PHONE_CALLS = {
    route_shape(*call) for call in re.findall(r"^//\s+(PUT|POST)\s+(/v1/\S+)", SYNC_API_DART, re.M)
}

NO_ACTIVITY_CALL = "DRIFT: sync_api.dart:3 lists no {} (API.md §9 Flutter contract; flutter-engineer)"


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(call, marks=pytest.mark.xfail(strict=True, reason=NO_ACTIVITY_CALL.format(call)))
        for call in ACTIVITY_CALLS
    ],
)
def test_the_phone_lists_every_activity_write(call: str) -> None:
    assert route_shape(*call.split()) in PHONE_CALLS
