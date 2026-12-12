"""`purge_account` (queued when an account closes) and the nightly `purge_expired` (ARCHITECTURE §10)."""

import uuid
from typing import Any

import structlog

from app.services import account_deletion, retention
from app.services.meta import MetaService
from app.services.retention import PurgeFailed

log = structlog.get_logger()


async def purge_account(ctx: dict[str, Any], user_id: str) -> None:
    """A failure is raised as PurgeFailed; the daily sweep runs an unfinished account purge again."""
    try:
        async with ctx["sessionmaker"]() as session:
            await account_deletion.purge_account(session, ctx["storage"], ctx["redis"], uuid.UUID(user_id))
    except Exception as exc:
        log.warning("account_purge_failed", error_type=type(exc).__name__)
        raise PurgeFailed(type(exc).__name__) from None
    log.info("account_purged")


async def purge_expired(ctx: dict[str, Any]) -> None:
    """A failed account or sweep doesn't stop the rest, and fails the job at the end (logged inside); this
    also catches what is left (the settings read, the database gone)."""
    try:
        async with ctx["sessionmaker"]() as session:
            meta = MetaService(session, ctx["configuration"])
            removed = await retention.purge_expired(session, ctx["storage"], ctx["redis"], meta)
    except PurgeFailed:
        raise
    except Exception as exc:
        log.error("purge_expired_failed", error_type=type(exc).__name__)
        raise PurgeFailed(type(exc).__name__) from None
    log.info("purge_expired", **removed)
