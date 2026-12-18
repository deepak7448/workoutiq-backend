"""JOBS_MODE=inline: the arq workers run inside the API process (ARCHITECTURE §10.2), and the outside
scheduler starts the timed jobs through POST /api/v1/internal/cron/{job}."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest
from arq.worker import Worker
from pydantic import SecretStr

from app.clients.email import EMAIL_QUEUE, EmailMessage
from app.core.config import Settings
from app.services.uploads import VIDEO_QUEUE
from app.worker import inline
from app.worker import main as worker_main
from tests.conftest import Api, running_app
from tests.fakes import FakeEmailClient

pytestmark = pytest.mark.integration

SECRET = "fake-test-cron-secret-long-enough-0123456789"
CRON = "/api/v1/internal/cron"
PURGE_JOB = "arq:job:cron:purge_expired"
# The in-process workers poll Redis every 0.5 s (arq's default).
WAIT_S = 10


@pytest.fixture
def inline_settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"jobs_mode": "inline", "cron_secret": SecretStr(SECRET)})


@pytest.fixture
def outbox(monkeypatch: pytest.MonkeyPatch) -> FakeEmailClient:
    """The email worker's real startup with a fake client (ConsoleEmail refuses ENV=test)."""
    fake = FakeEmailClient()
    monkeypatch.setattr(worker_main, "email_client", lambda settings: fake)
    return fake


@pytest.fixture
async def inline_api(
    migrated_db: None, inline_settings: Settings, outbox: FakeEmailClient
) -> AsyncIterator[Any]:
    """The app with its workers inside; empty queues in the tests' Redis DB."""
    async with running_app(inline_settings) as (app, client):
        await app.state.redis.flushdb()
        yield app, client


async def until(check: Callable[[], Awaitable[bool]]) -> None:
    async with asyncio.timeout(WAIT_S):
        while not await check():  # noqa: ASYNC110 the state is in Redis or a worker, not an event here
            await asyncio.sleep(0.05)


def cron_headers(secret: str = SECRET) -> dict[str, str]:
    return {"X-Cron-Secret": secret}


def fake_purge(monkeypatch: pytest.MonkeyPatch, job: Callable[[dict[str, Any]], Awaitable[None]]) -> None:
    """Puts `job` in place of the nightly purge; it must be named purge_expired (the scheduler's name)."""
    cron_job = next(job for job in worker_main.WorkerSettings.cron_jobs if job.name == "cron:purge_expired")
    monkeypatch.setattr(cron_job, "coroutine", job)


# --- the workers inside the API ---


async def test_a_queued_email_is_sent_by_the_api_process(inline_api: Any, outbox: FakeEmailClient) -> None:
    app, _ = inline_api

    await app.state.email.send(
        EmailMessage(to="asha@example.com", template="verify_email", params={"code": "1"})
    )

    async def sent() -> bool:
        return bool(outbox.sent)

    await until(sent)
    assert outbox.last_code("asha@example.com") == "1"


async def test_the_scheduler_runs_the_nightly_purge_once_at_a_time(inline_api: Any) -> None:
    app, client = inline_api
    redis = app.state.redis

    first = await client.post(f"{CRON}/purge_expired", headers=cron_headers())

    assert (first.status_code, first.json()) == (202, {"job": "purge_expired", "queued": True})

    async def finished() -> bool:
        return not await redis.exists(PURGE_JOB)

    await until(finished)  # the real job ran against the test database
    again = await client.post(f"{CRON}/purge_expired", headers=cron_headers())
    assert again.json()["queued"] is True


async def test_a_running_job_finishes_when_the_api_stops(
    migrated_db: None, inline_settings: Settings, outbox: FakeEmailClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, done = asyncio.Event(), []

    async def purge_expired(ctx: dict[str, Any]) -> None:
        started.set()
        await asyncio.sleep(0.3)
        done.append(True)

    fake_purge(monkeypatch, purge_expired)
    async with running_app(inline_settings) as (app, client):
        await app.state.redis.flushdb()
        await client.post(f"{CRON}/purge_expired", headers=cron_headers())
        async with asyncio.timeout(WAIT_S):
            await started.wait()
        redis = app.state.redis
    # The lifespan waited for it (within STOP_GRACE_S) before closing.
    assert done == [True]
    assert not await redis.exists(PURGE_JOB)


async def test_a_job_past_the_grace_period_is_queued_again(
    migrated_db: None, inline_settings: Settings, outbox: FakeEmailClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, cancelled = asyncio.Event(), []

    async def purge_expired(ctx: dict[str, Any]) -> None:
        started.set()
        try:
            await asyncio.sleep(WAIT_S)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    fake_purge(monkeypatch, purge_expired)
    monkeypatch.setattr(inline, "STOP_GRACE_S", 0.1)
    async with running_app(inline_settings) as (app, client):
        await app.state.redis.flushdb()
        await client.post(f"{CRON}/purge_expired", headers=cron_headers())
        async with asyncio.timeout(WAIT_S):
            await started.wait()
    async with running_app(inline_settings.model_copy(update={"jobs_mode": "worker"})) as (app, _):
        # Still queued for the next instance (arq runs a cancelled job again).
        queued = await app.state.redis.zscore("arq:queue", "cron:purge_expired")
        await app.state.redis.flushdb()

    assert cancelled == [True]
    assert queued is not None


async def test_a_worker_whose_loop_failed_polls_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Redis error ends arq's poll loop; in the API the loop starts again."""
    calls = 0

    class Flaky:
        queue_name = "arq:queue"

        async def main(self) -> None:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise ConnectionError("redis gone")
            await asyncio.sleep(WAIT_S)

    monkeypatch.setattr(inline, "RESTART_DELAY_S", 0)
    task = asyncio.create_task(inline.keep_polling(Flaky()))  # type: ignore[arg-type]

    async def restarted() -> bool:
        return calls == 2

    await until(restarted)
    task.cancel()


# --- the same workers as the arq command ---


async def test_inline_workers_are_the_arq_workers(inline_settings: Settings) -> None:
    """Same queues, timeouts, retries and concurrency as `arq app.worker.main.*`; the timed jobs keep their
    cron timeouts; no video worker without an encoder (no ffmpeg in the API)."""
    default, email = (
        inline.build_worker(worker_main.WorkerSettings, inline_settings),
        inline.build_worker(worker_main.EmailWorkerSettings, inline_settings),
    )
    video = inline.build_worker(worker_main.VideoWorkerSettings, inline_settings)
    timed = {job.name: job.timeout_s for job in inline.timed_jobs()}
    workers: list[Worker] = [default, email, video]

    assert timed == {
        "reconcile_subscriptions": worker_main.RECONCILE_TIMEOUT_S,
        "purge_expired": worker_main.PURGE_TIMEOUT_S,
    }
    assert (default.queue_name, default.job_timeout_s, default.max_jobs) == ("arq:queue", 300, 10)
    assert default.functions["build_data_export"].timeout_s == worker_main.EXPORT_JOB_TIMEOUT_S
    assert (email.queue_name, email.max_tries) == (EMAIL_QUEUE, worker_main.EMAIL_MAX_TRIES)
    assert (video.queue_name, video.max_jobs) == (VIDEO_QUEUE, 1)
    assert video.job_timeout_s == worker_main.VIDEO_JOB_TIMEOUT_S
    for worker in workers:
        assert worker.keep_result_s == 0
        assert worker.on_startup is None  # run once by jobs_in_process, not at each restart
        assert worker.ctx == {"settings": inline_settings}
        await worker.pool.aclose()


async def test_no_video_worker_without_an_encoder(inline_api: Any) -> None:
    """Video uploads are refused there (tests/admin/test_media.py); the video queue has no worker."""
    app, _ = inline_api

    await app.state.redis.enqueue_job("process_upload", "x", _queue_name=VIDEO_QUEUE)
    await asyncio.sleep(1)

    assert await app.state.redis.zcard(VIDEO_QUEUE) == 1


# --- the scheduler's route ---


@pytest.mark.parametrize("headers", [{}, cron_headers("wrong-secret"), cron_headers(SECRET + "x")])
async def test_the_cron_route_needs_the_secret(api: Api, inline_settings: Settings, headers: Any) -> None:
    api.app.state.settings = inline_settings

    response = await api.client.post(f"{CRON}/purge_expired", headers=headers)

    assert (response.status_code, response.json()["error"]["code"]) == (401, "unauthenticated")
    assert await api.app.state.redis.zcard("arq:queue") == 0


@pytest.mark.parametrize(
    "change",
    [{}, {"jobs_mode": "worker"}, {"cron_secret": None}],
    ids=["worker", "worker+secret", "no-secret"],
)
async def test_the_cron_route_is_absent_unless_inline_with_a_secret(
    api: Api, inline_settings: Settings, change: dict[str, Any]
) -> None:
    if change:
        api.app.state.settings = inline_settings.model_copy(update=change)

    response = await api.client.post(f"{CRON}/purge_expired", headers=cron_headers())

    assert (response.status_code, response.json()["error"]["code"]) == (404, "not_found")


async def test_only_the_timed_jobs_can_be_started(api: Api, inline_settings: Settings) -> None:
    api.app.state.settings = inline_settings

    for job in ("purge_account", "report_queue_depth", "nope"):
        response = await api.client.post(f"{CRON}/{job}", headers=cron_headers())
        assert response.status_code == 404, job
    assert await api.app.state.redis.zcard("arq:queue") == 0


async def test_a_second_call_while_queued_starts_nothing(api: Api, inline_settings: Settings) -> None:
    """The `api` fixture runs no worker, so the first job stays queued."""
    api.app.state.settings = inline_settings

    first = await api.client.post(f"{CRON}/reconcile_subscriptions", headers=cron_headers())
    second = await api.client.post(f"{CRON}/reconcile_subscriptions", headers=cron_headers())

    assert (first.status_code, first.json()["queued"]) == (202, True)
    assert (second.status_code, second.json()["queued"]) == (202, False)
    assert await api.app.state.redis.zrange("arq:queue", 0, -1) == [b"cron:reconcile_subscriptions"]
