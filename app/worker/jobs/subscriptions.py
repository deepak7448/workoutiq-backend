"""`reconcile_subscriptions`: hourly (ARCHITECTURE §10), re-checks subscriptions near the end of their period
in case a store notification was lost."""

from typing import Any

import structlog

from app.services.meta import MetaService
from app.services.subscriptions import SubscriptionsService

log = structlog.get_logger()


class ReconcileFailed(Exception):
    """Raised in place of the real error: arq logs a failed job's exception, whose message could hold a
    database row's values."""


async def reconcile_subscriptions(ctx: dict[str, Any]) -> None:
    try:
        async with ctx["sessionmaker"]() as session:
            meta = MetaService(session, ctx["configuration"])
            await SubscriptionsService(session, meta, ctx["play_billing"], ctx["app_store"]).reconcile()
    except Exception as exc:
        log.warning("reconcile_failed", error_type=type(exc).__name__)
        raise ReconcileFailed(type(exc).__name__) from None
