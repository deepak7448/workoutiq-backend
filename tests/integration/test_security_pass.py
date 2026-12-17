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
API_HOST = "api.example.com"


@pytest.fixture(params=["staging", "prod"])
async def online(request: pytest.FixtureRequest, settings: Settings) -> AsyncIterator[AsyncClient]:
    online_settings = {"env": request.param, "admin_origin": ADMIN, "allowed_hosts": [API_HOST]}
    app = create_app(settings.model_copy(update=online_settings))
    async with AsyncClient(transport=ASGITransport(app=app), base_url=f"https://{API_HOST}") as client:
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


async def test_the_admin_may_send_if_none_match_and_read_the_etag(online: AsyncClient) -> None:
    preflight = {
        "Origin": ADMIN,
        "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "if-none-match",
    }
    allowed = await online.options("/api/v1/catalog", headers=preflight)
    answer = await online.get("/healthz", headers={"Origin": ADMIN})

    assert allowed.status_code == 200
    assert "if-none-match" in allowed.headers["Access-Control-Allow-Headers"].lower()
    assert "etag" in answer.headers["Access-Control-Expose-Headers"].lower()


@pytest.mark.parametrize(
    "host", ["evil.example", "localhost", "10.0.1.23:8000", "api.example.com.evil.example"]
)
async def test_a_request_for_another_host_is_400(online: AsyncClient, host: str) -> None:
    response = await online.get("/api/v1/me", headers={"Host": host})

    assert response.status_code == 400
    assert response.headers["X-Content-Type-Options"] == "nosniff"


async def test_the_api_host_passes(online: AsyncClient) -> None:
    response = await online.get("/api/v1/me", headers={"Host": f"{API_HOST}:443"})

    assert response.status_code == 401  # past the host check, at the sign-in check


async def test_trace_is_not_answered(online: AsyncClient) -> None:
    assert (await online.request("TRACE", "/healthz")).status_code == 405
