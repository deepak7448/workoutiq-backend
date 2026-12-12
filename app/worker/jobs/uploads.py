"""`process_upload`: queued by an upload's `complete` (ARCHITECTURE §10, §11a). Each purpose has its own
check; all of them run the shared pipeline's steps with no transaction open, then lock the row again and
leave the upload `ready` or `rejected`."""

import asyncio
import uuid
from typing import Any

import structlog
from arq import Retry
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services.admin.media import check_media, refuse
from app.services.anatomy_versions import check_glb
from app.services.uploads import CheckTools, check_photo, give_up, remove_files, upload_to_check

log = structlog.get_logger()


# A temporary storage or database failure is tried again (after 10 s, then 20 s); after the last try the
# upload is rejected with `upload_failed`, so it never stays pending.
UPLOAD_MAX_TRIES = 3
RETRY_STEP_S = 10
CHECKS = {
    "progress_photo": check_photo,
    "profile_photo": check_photo,
    "exercise_image": check_media,
    "exercise_video": check_media,
    "anatomy_glb": check_glb,
}
# How a purpose's upload is rejected when its check can't finish (the others only mark the row).
REFUSALS = {"exercise_image": refuse, "exercise_video": refuse}


async def check_upload(session: AsyncSession, tools: CheckTools, upload_id: uuid.UUID) -> None:
    """Its check, then one commit; files are removed only after it (the staging file and any file the
    check replaced), so a failed commit never leaves a row pointing at a deleted file."""
    row = await upload_to_check(session, upload_id)
    if row is None:
        return
    replaced = await CHECKS[row.purpose](session, tools, row)
    await session.commit()
    await remove_files(tools.storage, row.staging_key, *replaced)


async def fail_upload(sessionmaker: async_sessionmaker[AsyncSession], upload_id: uuid.UUID) -> None:
    async with sessionmaker() as session:
        await give_up(session, upload_id, REFUSALS)


async def process_upload(ctx: dict[str, Any], upload_id: str) -> None:
    """The check runs under its own time limit, a little shorter than arq's job timeout: when it passes, the
    upload is rejected (`upload_failed`) and the job ends normally. A cancel (the worker stopping for a
    deploy) is not caught: arq runs the job again after the restart, and the row is still `pending`."""
    job_try: int = ctx["job_try"]
    tools = CheckTools(ctx["storage"], ctx["configuration"], ctx["rbac"], ctx.get("video_encoder"))
    time_limit = asyncio.timeout(ctx["upload_time_limit_s"])
    try:
        async with time_limit, ctx["sessionmaker"]() as session:
            await check_upload(session, tools, uuid.UUID(upload_id))
    except Exception as exc:
        if time_limit.expired():
            log.warning("upload_check_timed_out", job_try=job_try)
            await fail_upload(ctx["sessionmaker"], uuid.UUID(upload_id))
            return
        # The type only: an exception's text could hold an id or key.
        log.warning("upload_check_failed", error_type=type(exc).__name__, job_try=job_try)
        if job_try < UPLOAD_MAX_TRIES:
            raise Retry(defer=RETRY_STEP_S * job_try) from None
        await fail_upload(ctx["sessionmaker"], uuid.UUID(upload_id))
