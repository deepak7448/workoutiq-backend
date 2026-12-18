"""The timed jobs when the API runs the jobs itself (JOBS_MODE=inline, ARCHITECTURE §10.2): an outside
scheduler calls POST /api/v1/internal/cron/{job}, because an idle instance can be stopped and then no clock
runs. The job goes on the default queue like any other, for the workers inside the API."""

from arq.connections import ArqRedis

from app.core.errors import AppError
from app.core.messages import ErrorCode

CRON_JOBS = ("reconcile_subscriptions", "purge_expired")


async def start_cron_job(queue: ArqRedis, job: str) -> bool:
    """False when it is already queued or running: a fixed job id, which arq won't queue twice."""
    if job not in CRON_JOBS:
        raise AppError(ErrorCode.NOT_FOUND)
    return await queue.enqueue_job(job, _job_id=f"cron:{job}") is not None
