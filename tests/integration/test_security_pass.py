"""The phase 11 security pass (OWASP API8, security misconfiguration; docs/SECURITY.md): what an online server
shows to anyone. No lifespan is needed for these answers, so the app runs without its database."""

from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.main import create_app
from app.middleware.security_headers import SECURITY_HEADERS

pytestmark = pytest.mark.integration

ADMIN = "https://admin.example.com"


@pytest.fixture(params=["staging", "prod"])
async def online(request: pytest.FixtureRequest, settings: Settings) -> AsyncIterator[AsyncClient]:
    app = create_app(settings.model_copy(update={"env": request.param, "admin_origin": ADMIN}))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://api.example.com") as client:
        yield client


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"])
async def test_the_api_description_is_off_online(online: AsyncClient, path: str) -> None:
    assert (await online.get(path)).status_code == 404


@pytest.mark.parametrize("path", ["/healthz", "/no-such-route", "/api/v1/me"])
async def test_every_answer_has_the_security_headers(online: AsyncClient, path: str) -> None:
    response = await online.get(path)

    for name, value in SECURITY_HEADERS.items():
        assert response.headers[name] == value
    assert response.headers["Content-Security-Policy"] == "default-src 'none'; frame-ancestors 'none'"
    assert response.headers["Cache-Control"] == "no-store"


async def test_only_the_admin_origin_may_call_with_cookies(online: AsyncClient) -> None:
    def preflight(origin: str) -> dict[str, str]:
        return {"Origin": origin, "Access-Control-Request-Method": "POST"}

    allowed = await online.options("/api/v1/auth/admin/login", headers=preflight(ADMIN))
    refused = await online.options("/api/v1/auth/admin/login", headers=preflight("https://evil.example"))

    assert allowed.headers["Access-Control-Allow-Origin"] == ADMIN
    assert allowed.headers["Access-Control-Allow-Credentials"] == "true"
    assert "Access-Control-Allow-Origin" not in refused.headers


async def test_trace_is_not_answered(online: AsyncClient) -> None:
    assert (await online.request("TRACE", "/healthz")).status_code == 405
