import pytest
from alembic.script import ScriptDirectory

from app.core.config import Settings
from tests.conftest import ClientFactory

# Nothing listens on port 1, so this stands in for "Redis is down" without touching the real one.
UNREACHABLE_REDIS = "redis://127.0.0.1:1/0"


async def test_healthz_ok(make_client: ClientFactory, settings: Settings) -> None:
    async with make_client(settings) as client:
        response = await client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_readyz_ok_when_db_and_redis_are_up(make_client: ClientFactory, settings: Settings) -> None:
    async with make_client(settings) as client:
        response = await client.get("/readyz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "db": "ok", "redis": "ok", "migrations": "ok"}


async def test_readyz_503_when_redis_is_down(make_client: ClientFactory, settings: Settings) -> None:
    redis_down = settings.model_copy(update={"redis_url": UNREACHABLE_REDIS})
    async with make_client(redis_down) as client:
        response = await client.get("/readyz")

    assert response.status_code == 503
    assert response.json() == {"status": "fail", "db": "ok", "redis": "fail", "migrations": "ok"}


async def test_readyz_stays_200_when_the_schema_is_not_this_releases(
    make_client: ClientFactory, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deploy migrates first: the old tasks keep serving the newer schema (and so do rolled-back ones)."""
    monkeypatch.setattr(ScriptDirectory, "get_current_head", lambda _self: "an_older_release")
    async with make_client(settings) as client:
        response = await client.get("/readyz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "db": "ok", "redis": "ok", "migrations": "fail"}


# The load balancer's health check sends the target's private IP as Host.
TARGET_IP_HOST = {"Host": "10.0.11.23:8000"}


async def test_health_checks_answer_the_load_balancers_ip_host(
    make_client: ClientFactory, settings: Settings
) -> None:
    async with make_client(settings) as client:
        live = await client.get("/healthz", headers=TARGET_IP_HOST)
        ready = await client.get("/readyz", headers=TARGET_IP_HOST)
        other = await client.get("/api/v1/me", headers=TARGET_IP_HOST)

    assert (live.status_code, ready.status_code) == (200, 200)
    assert other.status_code == 400  # only the health checks skip the host check
