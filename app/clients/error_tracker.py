"""Sentry, on staging and prod only (DECISIONS D-13, decided 2026-12-12). Off when SENTRY_DSN is unset (dev,
test). An error report carries the exception's type, the stack (code lines, no variables), the route template
and the release; never a body, header, cookie, query string, path, email, user, log line or health value. Two
layers: the SDK is told to collect none of it, and `scrubbed` keeps only an allow-list before anything is
sent."""

from typing import Any, cast

import sentry_sdk
from sentry_sdk.integrations.arq import ArqIntegration
from sentry_sdk.integrations.fastapi import FastApiIntegration
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.integrations.starlette import StarletteIntegration
from sentry_sdk.types import Event, Hint

from app.core.config import Settings

OFF: Any = {"mode": "off"}
COLLECT_NOTHING: Any = {
    "user_info": False,
    "cookies": OFF,
    "http_headers": {"request": OFF},
    "http_bodies": [],
    "url_query_params": OFF,
    "gen_ai": {"inputs": False, "outputs": False},
    "database_query_data": False,
    "queues": False,  # arq job arguments (user ids, emails, codes)
    "stack_frame_variables": False,
}
# The only top-level event fields sent (an allow-list, so a field a new SDK version adds is dropped too).
KEPT_FIELDS = frozenset(
    {"event_id", "timestamp", "platform", "level", "environment", "release", "sdk", "exception"}
)


def scrubbed(sentry_event: Event, _hint: Hint | None = None) -> Event:
    """Keeps the request's method and its route template (`/api/v1/workouts/{workout_id}`, never the
    path itself, which can hold an id or an email), and each exception's type and stack without its
    message (a database error's text can hold row values)."""
    event = cast(dict[str, Any], sentry_event)
    kept: dict[str, Any] = {field: event[field] for field in KEPT_FIELDS & event.keys()}
    # A transaction named from a matched route or a job is a template; one named from the raw URL isn't.
    if event.get("transaction") and (event.get("transaction_info") or {}).get("source") != "url":
        kept["transaction"] = event["transaction"]
    if request := event.get("request"):
        kept["request"] = {"method": request.get("method")}
    for exception in kept.get("exception", {}).get("values", []):
        exception.pop("value", None)
        for frame in (exception.get("stacktrace") or {}).get("frames", []):
            frame.pop("vars", None)
    return cast(Event, kept)


def init_error_tracker(settings: Settings, transport: Any = None) -> None:
    """Called once per process, before the app or the arq worker is built. `transport` is for tests."""
    if settings.sentry_dsn is None:
        return
    sentry_sdk.init(
        dsn=settings.sentry_dsn.get_secret_value(),
        environment=settings.env,  # the release comes from SENTRY_RELEASE (the image's git SHA)
        data_collection=COLLECT_NOTHING,
        max_breadcrumbs=0,
        before_send=scrubbed,
        traces_sample_rate=None,  # errors only: no traces, no profiles
        auto_enabling_integrations=False,
        integrations=[StarletteIntegration(), FastApiIntegration(), ArqIntegration()],
        # Our own log lines go to CloudWatch; Sentry gets exceptions only.
        disabled_integrations=[LoggingIntegration],
        transport=transport,
    )
