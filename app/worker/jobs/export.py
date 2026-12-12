"""`build_data_export`: queued by `POST /v1/me/export` (ARCHITECTURE §10, API.md §16)."""

import asyncio
import uuid
from datetime import timedelta
from typing import Any

import structlog
from arq import Retry

from app.clients.email import QueuedEmailClient
from app.services.export import ExportService
from app.services.meta import MetaService

log = structlog.get_logger()

# A storage or database failure is tried again (after 30 s, then 60 s); after the last try the export is
# `failed` and the person can ask again.
EXPORT_MAX_TRIES = 3
RETRY_STEP_S = 30
# The "ready" email is dropped if it hasn't gone by then: no export file lives longer
# (`retention.export_file_hours` is at most 24).
EMAIL_EXPIRES = timedelta(hours=24)


async def build_data_export(ctx: dict[str, Any], export_id: str) -> None:
    """The build runs under its own time limit, a little shorter than arq's job timeout: when it passes, the
    export is `failed` (the person can ask again) and the job ends normally. A cancel (the worker stopping
    for a deploy) is not caught: arq runs the job again after the restart, and the row is still running."""
    job_try: int = ctx["job_try"]
    time_limit = asyncio.timeout(ctx["export_time_limit_s"])
    try:
        async with time_limit, ctx["sessionmaker"]() as session:
            exports = ExportService(
                session, ctx["storage"], ctx["redis"], MetaService(session, ctx["configuration"])
            )
            await exports.build(uuid.UUID(export_id), QueuedEmailClient(ctx["redis"], EMAIL_EXPIRES))
    except Exception as exc:
        # The type only: a database error's text can hold the person's values.
        log.warning("export_failed", error_type=type(exc).__name__, job_try=job_try)
        if not time_limit.expired() and job_try < EXPORT_MAX_TRIES:
            raise Retry(defer=RETRY_STEP_S * job_try) from None
        await fail_export(ctx, uuid.UUID(export_id))


async def fail_export(ctx: dict[str, Any], export_id: uuid.UUID) -> None:
    async with ctx["sessionmaker"]() as session:
        exports = ExportService(
            session, ctx["storage"], ctx["redis"], MetaService(session, ctx["configuration"])
        )
        await exports.fail(export_id)
