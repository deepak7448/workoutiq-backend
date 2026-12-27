"""JOBS_MODE=inline (ARCHITECTURE §10.2, user decision 2026-12-18): the arq workers run inside the API
process, for a host that runs only a web app (FastAPI Cloud). They are the workers of app/worker/main.py with
the same jobs, timeouts, retries and concurrency; only the process differs. Jobs still wait in Redis, so the
API queues them as before, and a job an instance didn't finish (a deploy, a scale-down) is run again by the
next instance that runs. Timed jobs come from an outside scheduler instead of arq's cron
(services/cron.py)."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from arq.connections import ArqRedis
from arq.worker import Function, Worker, create_worker, func

from app.core.config import REDIS_OPTIONS, Settings
from app.services.cron import CRON_JOBS
from app.worker.main import EmailWorkerSettings, VideoWorkerSettings, WorkerSettings

log = structlog.get_logger()

# On shutdown, running jobs get this long to finish. arq queues the rest again (a cancelled job runs again).
STOP_GRACE_S = 20
# arq's poll loop ends at the first Redis error (the arq command then exits and is restarted); in the API it
# is started again after this pause.
RESTART_DELAY_S = 5


def timed_jobs() -> list[Function]:
    """The cron jobs the scheduler may start, as plain jobs of the default worker, with the same timeouts."""
    return [
        func(job.coroutine, name=job.coroutine.__name__, timeout=job.timeout_s)
        for job in WorkerSettings.cron_jobs
        if job.coroutine.__name__ in CRON_JOBS
    ]


def build_worker(settings_cls: type, settings: Settings, **overrides: object) -> Worker:
    return create_worker(
        settings_cls,
        # Its own pool: close() closes it.
        redis_pool=ArqRedis.from_url(settings.redis_url, **REDIS_OPTIONS),
        ctx={"settings": settings},
        handle_signals=False,  # uvicorn owns the signals; the lifespan stops the workers
        on_startup=None,  # run once by `jobs_in_process`; main() would run it again at each restart
        **overrides,
    )


async def start_workers(settings: Settings) -> list[Worker]:
    default = build_worker(
        WorkerSettings, settings, functions=[*WorkerSettings.functions, *timed_jobs()], cron_jobs=None
    )
    await WorkerSettings.on_startup(default.ctx)
    email = build_worker(EmailWorkerSettings, settings)
    await EmailWorkerSettings.on_startup(email.ctx)
    workers = [default, email]
    # No ffmpeg here: videos are checked only in the encoder's container (Settings.video_uploads_on).
    if settings.video_encoder_url:
        video = build_worker(VideoWorkerSettings, settings)
        await VideoWorkerSettings.on_startup(video.ctx)
        workers.append(video)
    return workers


async def keep_polling(worker: Worker) -> None:
    while True:
        try:
            await worker.main()
        except Exception as exc:
            log.error("job_worker_stopped", queue=worker.queue_name, error_type=type(exc).__name__)
        await asyncio.sleep(RESTART_DELAY_S)


@asynccontextmanager
async def jobs_in_process(settings: Settings) -> AsyncIterator[None]:
    workers = await start_workers(settings)
    polling = [asyncio.create_task(keep_polling(worker)) for worker in workers]
    try:
        yield
    finally:
        await stop(workers, polling)


async def stop(workers: list[Worker], polling: list[asyncio.Task[None]]) -> None:
    for worker in workers:
        worker.allow_pick_jobs = False
    running = [task for worker in workers for task in worker.tasks.values()]
    if running:
        await asyncio.wait(running, timeout=STOP_GRACE_S)
    for task in polling:
        task.cancel()
    await asyncio.gather(*polling, return_exceptions=True)
    for worker in workers:
        try:
            await worker.close()  # cancels what still runs (arq queues it again), then on_shutdown
        except Exception as exc:
            log.error("job_worker_not_closed", queue=worker.queue_name, error_type=type(exc).__name__)
