"""Sentry (DECISIONS D-13): a crash is reported, but nothing personal goes with it."""

import json
from collections.abc import Iterator
from typing import Any, cast

import pytest
import sentry_sdk
from asgi_lifespan import LifespanManager
from fastapi import Request
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sentry_sdk.envelope import Envelope
from sentry_sdk.transport import Transport
from sentry_sdk.types import Event

from app.clients.error_tracker import init_error_tracker, scrubbed
from app.core.config import Settings
from app.main import create_app

EMAIL = "person@example.com"
TOKEN = "secret-access-token-value"
WEIGHT = "81.5"
HEART_RATE = "151"


class CapturedEvents(Transport):
    """Keeps the events in memory instead of sending them."""

    events: list[dict[str, Any]] = []  # noqa: RUF012 one list per test (reset by the fixture)

    def capture_envelope(self, envelope: Envelope) -> None:
        self.events.extend(item.payload.json for item in envelope.items if item.payload.json is not None)


@pytest.fixture
def sentry(settings: Settings) -> Iterator[list[dict[str, Any]]]:
    CapturedEvents.events = []
    dsn = SecretStr("https://fake-test-key@o0.ingest.sentry.io/0")
    init_error_tracker(settings.model_copy(update={"sentry_dsn": dsn}), transport=CapturedEvents)
    yield CapturedEvents.events
    sentry_sdk.get_client().close()
    sentry_sdk.get_global_scope().set_client(None)  # off again for the other tests


async def crash(email: str, request: Request) -> None:
    body = await request.json()
    heart_rate = HEART_RATE  # a local variable the report must not carry
    raise RuntimeError(f"failed for {body['email']} at {heart_rate} bpm")


@pytest.mark.integration
async def test_a_crash_is_reported_without_personal_data(
    migrated_db: None, settings: Settings, sentry: list[dict[str, Any]]
) -> None:
    app = create_app(settings)
    app.add_api_route("/crash/{email}", crash, methods=["POST"])
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with LifespanManager(app), AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post(
            f"/crash/{EMAIL}?email={EMAIL}",
            json={"email": EMAIL, "weight_kg": float(WEIGHT)},
            headers={"Authorization": f"Bearer {TOKEN}", "Cookie": f"__Host-session={TOKEN}"},
        )
    sentry_sdk.flush()

    assert response.status_code == 500
    [event] = [event for event in sentry if event.get("exception")]
    assert event["exception"]["values"][-1]["type"] == "RuntimeError"
    assert event["request"] == {"method": "POST"}
    assert event["transaction"] == "/crash/{email}"  # the route template, not the path
    sent = json.dumps(sentry)
    for value in (EMAIL, TOKEN, WEIGHT, HEART_RATE, "Authorization", "Cookie", "weight_kg"):
        assert value not in sent


def test_scrubbed_drops_everything_personal() -> None:
    """The second layer, on an event as an integration could build it (arq job arguments, a log line, a
    field this code doesn't know)."""
    event = {
        "transaction": f"/api/v1/me/{EMAIL}",
        "transaction_info": {"source": "url"},  # a raw path, not a route template
        "tags": {"email": EMAIL},
        "contexts": {"arq-job": {"args": [EMAIL]}},
        "something_new": EMAIL,
        "request": {
            "method": "PUT",
            "url": f"https://api.example.com/api/v1/me?email={EMAIL}#top",
            "query_string": f"email={EMAIL}",
            "headers": {"Authorization": f"Bearer {TOKEN}"},
            "cookies": {"__Host-session": TOKEN},
            "data": {"weight_kg": WEIGHT},
        },
        "user": {"email": EMAIL, "ip_address": "203.0.113.9"},
        "extra": {"arq-job": {"task": "send_email", "args": [EMAIL, "123456"]}},
        "breadcrumbs": {"values": [{"message": f"sent to {EMAIL}"}]},
        "logentry": {"message": f"failed for {EMAIL}"},
        "exception": {
            "values": [
                {
                    "type": "IntegrityError",
                    "value": f"Key (email)=({EMAIL}) already exists",
                    "stacktrace": {"frames": [{"function": "save", "vars": {"heart_rate": HEART_RATE}}]},
                }
            ]
        },
    }

    sent = json.dumps(scrubbed(cast(Event, event)))

    assert json.loads(sent)["request"] == {"method": "PUT"}
    assert "IntegrityError" in sent
    for value in (EMAIL, TOKEN, WEIGHT, HEART_RATE, "123456", "203.0.113.9"):
        assert value not in sent


def test_off_without_a_dsn(settings: Settings) -> None:
    init_error_tracker(settings)

    assert not sentry_sdk.get_client().is_active()
