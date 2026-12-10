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
