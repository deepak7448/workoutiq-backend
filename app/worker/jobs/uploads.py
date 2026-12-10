"""`process_upload`: queued by `POST /v1/uploads/{id}/complete` (ARCHITECTURE §10, §11a)."""

import uuid
from typing import Any

import structlog
from arq import Retry

from app.services.uploads import give_up
from app.services.uploads import process_upload as check_upload

log = structlog.get_logger()


# A temporary storage or database failure is tried again (after 10 s, then 20 s); after the last try the
# upload is rejected with `upload_failed`, so it never stays pending.
UPLOAD_MAX_TRIES = 3
RETRY_STEP_S = 10


async def process_upload(ctx: dict[str, Any], upload_id: str) -> None:
    job_try: int = ctx["job_try"]
    try:
        async with ctx["sessionmaker"]() as session:
            await check_upload(session, ctx["storage"], ctx["configuration"], uuid.UUID(upload_id))
    except Exception as exc:
        # The type only: an exception's text could hold an id or key.
        log.warning("upload_check_failed", error_type=type(exc).__name__, job_try=job_try)
        if job_try < UPLOAD_MAX_TRIES:
            raise Retry(defer=RETRY_STEP_S * job_try) from None
        async with ctx["sessionmaker"]() as session:
            await give_up(session, uuid.UUID(upload_id))
