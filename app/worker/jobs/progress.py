"""`refresh_progress_records`: queued after every workout change (ARCHITECTURE §10)."""

import uuid
from typing import Any

import structlog

from app.services.progress import progress_revision_key, refresh_records

log = structlog.get_logger()


class ProgressRebuildFailed(Exception):
    """Raised in place of the real error: arq logs a failed job's exception, and a database error's message
    can hold the query parameters (kg, reps, ids)."""


async def refresh_progress_records(ctx: dict[str, Any], user_id: str, revision: int) -> None:
    latest = await ctx["redis"].get(progress_revision_key(user_id))
    if latest is not None and int(latest) > revision:
        return  # a newer change queued its own rebuild, which will see this one too
    try:
        async with ctx["sessionmaker"]() as session:
            await refresh_records(session, uuid.UUID(user_id), ctx["valid_reps"])
    except Exception as exc:
        log.warning("progress_rebuild_failed", error_type=type(exc).__name__)
        raise ProgressRebuildFailed(type(exc).__name__) from None
