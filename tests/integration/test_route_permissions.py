"""Every route is either listed as public here or needs a token; every admin route checks the matrix
(spec §30 "Permission tests", ARCHITECTURE §17 API5)."""

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute

from app.api.deps import session_token
from app.main import create_app
from tests.conftest import Api

pytestmark = pytest.mark.integration

PUBLIC = {
    "/healthz",
    "/readyz",
    "/api/v1/auth/register",
    "/api/v1/auth/verify-email",
    "/api/v1/auth/verify-email/resend",
    "/api/v1/auth/login",
    "/api/v1/auth/google",
    "/api/v1/auth/google/start",
    "/api/v1/auth/google/callback",
    "/api/v1/auth/admin/login",
    "/api/v1/auth/refresh",
    "/api/v1/auth/password/forgot",
    "/api/v1/auth/password/reset",
    "/api/v1/meta/app-config",
    "/api/v1/meta/catalog",
    # The catalogue (API.md §6, §7, §10); a premium program's body checks the caller inside.
    "/api/v1/catalog",
    "/api/v1/muscle-groups",
    "/api/v1/muscles",
    "/api/v1/muscles/{muscle_id}",
    "/api/v1/muscles/{muscle_id}/exercises",
    "/api/v1/exercises",
    "/api/v1/exercises/search",
    "/api/v1/exercises/{exercise_id}",
    "/api/v1/exercises/{exercise_id}/video",
    "/api/v1/equipment",
    "/api/v1/workout-categories",
    "/api/v1/programs",
    "/api/v1/programs/{program_id}",
    "/api/v1/nutrition/foods",
    "/api/v1/nutrition/foods/{food_id}",
    "/api/v1/nutrition/meal-plans",
    "/api/v1/subscriptions/plans",
    # The stores' webhooks prove themselves with the store's signature (Google OIDC, Apple JWS), not our
    # token; tests/integration/test_subscriptions.py checks that a forged one gets 401.
    "/api/v1/webhooks/google-play",
    "/api/v1/webhooks/app-store",
    # Our scheduler's key instead of a token, and absent (404) unless JOBS_MODE=inline with a CRON_SECRET;
    # tests/integration/test_inline_jobs.py checks both.
    "/api/v1/internal/cron/{job}",
}


def api_routes(routes: list[Any]) -> Iterator[APIRoute]:
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        elif hasattr(route, "original_router"):  # FastAPI 0.166 keeps included routers as branches
            yield from api_routes(route.original_router.routes)


def calls(dependant: Dependant) -> Iterator[Callable[..., Any]]:
    for dependency in dependant.dependencies:
        if dependency.call is not None:
            yield dependency.call
        yield from calls(dependency)


def test_routes_are_public_on_purpose_or_need_a_token(settings: Any) -> None:
    routes = list(api_routes(create_app(settings).routes))

    assert routes
    for route in routes:
        needs_token = session_token in calls(route.dependant)
        assert needs_token != (route.path in PUBLIC), f"{route.path}: public list and auth disagree"
        if route.path.startswith("/api/v1/admin"):
            assert any(hasattr(call, "permission") for call in calls(route.dependant)), route.path


async def test_every_protected_route_answers_401_without_a_token(api: Api) -> None:
    for route in api_routes(api.app.routes):
        if route.path in PUBLIC:
            continue
        for method in route.methods or ():
            response = await api.client.request(method, route.path.replace("{", "").replace("}", ""))
            assert response.status_code == 401, f"{method} {route.path}"
