"""Calls from our own scheduler, not the apps (JOBS_MODE=inline; ARCHITECTURE §10.2)."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path

from app.api.deps import QueueDep, require_cron_secret
from app.schemas.internal import CronRun
from app.services import cron

router = APIRouter(prefix="/api/v1/internal", tags=["internal"])


@router.post("/cron/{job}", status_code=202, dependencies=[Depends(require_cron_secret)])
async def start_cron_job(job: Annotated[str, Path(max_length=40)], queue: QueueDep) -> CronRun:
    """202 either way; the job runs in the background."""
    return CronRun(job=job, queued=await cron.start_cron_job(queue, job))
