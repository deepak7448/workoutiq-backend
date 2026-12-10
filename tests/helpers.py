"""Small steps the auth tests share."""

import base64
import copy
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from httpx import AsyncClient, Response
from sqlakeyset import serialize_bookmark
from sqlakeyset.types import Marker

from app.models.configuration import ConfigKey, Configuration
from tests.conftest import Api

PASSWORD = "correct-horse-battery"  # long and not in the common list


def register_body(email: str, **changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "email": email,
        "password": PASSWORD,
        "full_name": "Asha",
        "adult_confirmed": True,
        "accepted": {"terms": "v1", "privacy_notice": "v1"},
    }
    return body | changes


async def register(api: Api, email: str) -> Response:
    return await api.client.post("/api/v1/auth/register", json=register_body(email))


def verify_body(email: str, code: str, **changes: Any) -> dict[str, Any]:
    """The code screen sends the code with everything the register screen collected."""
    return register_body(email, **changes) | {"code": code}


async def verify_email(api: Api, email: str, **changes: Any) -> dict[str, Any]:
    """Enters the last code sent to `email`. Returns the `{user, tokens}` body."""
    request = verify_body(email, api.outbox.last_code(email), **changes)
    response = await api.client.post("/api/v1/auth/verify-email", json=request)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def sign_up(api: Api, email: str) -> dict[str, Any]:
    assert (await register(api, email)).status_code == 202
    return await verify_email(api, email)


def bearer(tokens: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


async def login(client: AsyncClient, email: str, password: str = PASSWORD) -> Response:
    return await client.post("/api/v1/auth/login", json={"email": email, "password": password})


def error_code(response: Response) -> str:
    code: str = response.json()["error"]["code"]
    return code


# --- workout sync (API.md §4) ---

SYNC_FIXTURES = Path(__file__).resolve().parent / "contract" / "fixtures" / "sync"
# Written by the phone's own test once flutter-engineer adds it (BUILD_PLAN phase 3, step 1).
PHONE_FIXTURES = Path(__file__).resolve().parents[2] / "workoutiq-mobile" / "test" / "fixtures" / "sync"


def sync_fixtures() -> dict[str, dict[str, Any]]:
    """The phone's payloads: its own files when they exist, else the temporary hand-written ones."""
    folder = PHONE_FIXTURES if any(PHONE_FIXTURES.glob("*.json")) else SYNC_FIXTURES
    return {file.stem: json.loads(file.read_text()) for file in sorted(folder.glob("*.json"))}


def workout_body(fixture: str = "manual", **changes: Any) -> dict[str, Any]:
    return copy.deepcopy(sync_fixtures()[fixture]) | changes


def flat_sets(body: dict[str, Any]) -> list[dict[str, Any]]:
    """What SyncService sends to C2: every set with its exercise_id added."""
    return [{**done, "exercise_id": x["exercise_id"]} for x in body["exercises"] for done in x["sets"]]


async def put_workout(client: AsyncClient, headers: dict[str, str], body: dict[str, Any]) -> Response:
    """C1 as the phone sends it: Idempotency-Key = the workout's client_uuid."""
    key = {"Idempotency-Key": body["client_uuid"]}
    return await client.put(f"/api/v1/workouts/{body['client_uuid']}", json=body, headers=headers | key)


async def put_sets(client: AsyncClient, headers: dict[str, str], body: dict[str, Any]) -> Response:
    return await client.put(
        f"/api/v1/workouts/{body['client_uuid']}/sets", json=flat_sets(body), headers=headers
    )


async def signed_in(api: Api, email: str = "asha@example.com") -> dict[str, str]:
    return bearer((await sign_up(api, email))["tokens"])


def raw_cursor(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def bookmark(*place: object, backwards: bool = False) -> str:
    """A history cursor as the server would make it (or a crafted one)."""
    return raw_cursor(serialize_bookmark(Marker(place, backwards)))


# --- imports and heart rate (API.md §4.1 C5 to C9) ---


async def save_heart_rate_to_account(
    client: AsyncClient, headers: dict[str, str], on: bool = True
) -> Response:
    """C8: the phone's "Save heart rate to your account" switch."""
    return await client.put("/api/v1/me/settings", json={"hr_to_account": on}, headers=headers)


def heart_rate_body(**changes: Any) -> dict[str, Any]:
    """The phone's `HeartRateSummary.toJson()`."""
    return {"average_bpm": 128, "max_bpm": 161, "device": "Chest strap"} | changes


async def put_heart_rate(
    client: AsyncClient, headers: dict[str, str], kind: str, ref: str, body: dict[str, Any] | None = None
) -> Response:
    return await client.put(
        f"/api/v1/heart-rate/{kind}/{ref}", json=body or heart_rate_body(), headers=headers
    )


def import_body(**changes: Any) -> dict[str, Any]:
    """C9's body (API.md §4.2 ImportedUpload)."""
    body = {
        "type": "strength_training",
        "started_at": "2026-12-01T19:20:00+05:30",
        "duration_s": 2460,
        "recorded_by": "Fitness watch app",
        "note": None,
        "duplicate_choice": None,
        "overlaps_workout_client_uuid": None,
    }
    return body | changes


async def put_import(
    client: AsyncClient,
    headers: dict[str, str],
    record_id: str,
    body: dict[str, Any] | None = None,
    platform: str = "health_connect",
) -> Response:
    return await client.put(
        f"/api/v1/imported-workouts/{platform}/{record_id}", json=body or import_body(), headers=headers
    )


# --- activity (API.md §9) ---

ALL_ACTIVITY_TYPES = [
    "workouts_read",
    "steps_read",
    "distance_read",
    "active_energy_read",
    "exercise_duration_read",
    "sleep_read",
]


async def save_activity_to_account(client: AsyncClient, headers: dict[str, str], on: bool = True) -> Response:
    """The "Save activity to your account" switch (C8 style)."""
    return await client.put("/api/v1/me/settings", json={"activity_to_account": on}, headers=headers)


async def connect_health(
    client: AsyncClient,
    headers: dict[str, str],
    granted: list[str] | None = None,
    platform: str = "health_connect",
) -> Response:
    body = {"granted_types": ALL_ACTIVITY_TYPES if granted is None else granted}
    return await client.put(f"/api/v1/health-connections/{platform}", json=body, headers=headers)


async def activity_ready(api: Api, email: str = "asha@example.com") -> dict[str, str]:
    """Signed in, switch on, Health Connect connected with every activity type allowed."""
    headers = await signed_in(api, email)
    await save_activity_to_account(api.client, headers)
    await connect_health(api.client, headers)
    return headers


def day_total(day: str, metric: str, value: float | str, unit: str) -> dict[str, Any]:
    return {"day": day, "metric": metric, "value": value, "unit": unit}


def activity_session(record_id: str, started_at: str, **changes: Any) -> dict[str, Any]:
    body = {
        "source_record_id": record_id,
        "type": "walking",
        "started_at": started_at,
        "duration_s": 1800,
        "distance_m": 2400.5,
        "active_energy_kcal": 120,
        "source_app": "Fitness watch app",
    }
    return body | changes


async def sync_activity(
    client: AsyncClient,
    headers: dict[str, str],
    days: list[dict[str, Any]] | None = None,
    sessions: list[dict[str, Any]] | None = None,
    platform: str = "health_connect",
) -> Response:
    body = {"platform": platform, "days": days or [], "sessions": sessions or []}
    return await client.post("/api/v1/activity/sync", json=body, headers=headers)


def values(node: Any) -> Iterator[Any]:
    """Every leaf value of parsed JSON (log lines), so tests match values, not substrings of the raw log."""
    if isinstance(node, dict):
        for value in node.values():
            yield from values(value)
    elif isinstance(node, list):
        for value in node:
            yield from values(value)
    else:
        yield node


async def save_config(api: Api, key: ConfigKey, value: Any) -> None:
    """Saves a configuration row and drops the app's cached copy, so the next request reads it."""
    async with api.db() as session:
        await session.merge(Configuration(key=key, value=value))
        await session.commit()
    api.app.state.configuration.loaded_at = None
