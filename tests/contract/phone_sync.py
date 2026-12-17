"""The requests of the phone's sync (tests/fixtures/phone_sync, see the README there), how to send them, and
the reads it makes after a log-in, as in its `lib/app/data/sync/*_kinds.dart`."""

import json
import re
import uuid
from pathlib import Path
from typing import Any

from httpx import AsyncClient, Response

FILE = Path(__file__).resolve().parents[1] / "fixtures" / "phone_sync" / "requests.json"
REQUESTS: list[tuple[str, Any]] = [(row["route"], row["body"]) for row in json.loads(FILE.read_text())]
# The phone's test first saves one of everything, then removes it all.
FIRST_DELETE = next(at for at, (route, _) in enumerate(REQUESTS) if route.startswith("DELETE"))
SAVES, REMOVALS = REQUESTS[:FIRST_DELETE], REQUESTS[FIRST_DELETE:]
BODIES = dict(reversed(SAVES))  # route → the first body saved there

SWITCH = "PUT /v1/me/settings"
WORKOUT = "00000000-0000-4000-8000-000000000002"

# How the phone reads the account after a log-in. Activity is read month by month, in the phone's time zone.
DECEMBER = "from=2026-12-01T00%3A00%3A00%2B05%3A30&to=2027-01-01T00%3A00%3A00%2B05%3A30"
READS = {
    "switches": "/v1/me",
    "routines": "/v1/me/routines",
    "favourites": "/v1/me/favorites",
    "workouts": "/v1/workouts?limit=50&include=sets",
    "food": "/v1/nutrition/meals?limit=200",
    "water": "/v1/nutrition/water?limit=200",
    "body": "/v1/measurements?limit=200",
    "goals": "/v1/activity/goals",
    "imports": "/v1/imported-workouts?limit=200",
    "connections": "/v1/health-connections",
    "activity_days": "/v1/activity/monthly-summary?month=2026-12",
    "activity_sessions": f"/v1/activity/sessions?{DECEMBER}&limit=200",
}


def key_of(route: str) -> dict[str, str]:
    """The phone's Idempotency-Key: a workout's own UUID on its PUT and DELETE, a new one per measurement."""
    if workout := re.fullmatch(r"(?:PUT|DELETE) /v1/workouts/(.+)", route):
        return {"Idempotency-Key": workout.group(1)}
    return {"Idempotency-Key": str(uuid.uuid4())} if route == "POST /v1/measurements" else {}


async def call(client: AsyncClient, headers: dict[str, str], route: str, body: Any = None) -> Response:
    method, path = route.split(" ", 1)
    return await client.request(method, f"/api{path}", json=body, headers=headers | key_of(route))


async def save_all(client: AsyncClient, headers: dict[str, str]) -> dict[str, Response]:
    """Saves everything the phone saves, in its order; the last answer of each route."""
    answers = {}
    for route, body in SAVES:
        answers[route] = await call(client, headers, route, body)
        assert answers[route].status_code in (200, 201, 204), f"{route}: {answers[route].text}"
    return answers


async def read(client: AsyncClient, headers: dict[str, str], kind: str) -> Any:
    response = await client.get(f"/api{READS[kind]}", headers=headers)
    assert response.status_code == 200, f"{READS[kind]}: {response.text}"
    return response.json()


def rows(answer: Any) -> list[Any]:
    """`ApiClient` puts a plain list under `items`, so the phone reads lists and pages alike."""
    found: list[Any] = answer if isinstance(answer, list) else answer["items"]
    return found


def phone_sends(method: str, path: str) -> bool:
    """`path` as API.md writes it, with `{name}` for each id."""
    ids_as_any = re.sub(r"\\{\w+\\}", "[^/]+", re.escape(path))
    return any(re.fullmatch(f"{method} {ids_as_any}", route) for route, _ in REQUESTS)
