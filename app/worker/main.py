"""arq worker: `uv run arq app.worker.main.WorkerSettings` (ARCHITECTURE §10)."""

import logging
from typing import Any, ClassVar

import structlog
from arq.connections import RedisSettings

from app.clients.email import ConsoleEmailClient, EmailMessage, Template
from app.core.config import get_settings
from app.core.logging import configure_logging

log = structlog.get_logger()


class EmailSendFailed(Exception):
    """Raised in place of the provider's error, whose message can hold the address: arq logs the job's
    exception."""


async def send_email(ctx: dict[str, Any], to: str, template: Template, params: dict[str, str]) -> None:
    try:
        await ctx["email"].send(EmailMessage(to=to, template=template, params=params))
    except Exception as exc:
        log.warning("email_failed", template=template, error_type=type(exc).__name__)
        raise EmailSendFailed(type(exc).__name__) from None


async def startup(ctx: dict[str, Any]) -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    # arq logs every job's arguments at INFO, and send_email's are an address and a code.
    logging.getLogger("arq").setLevel(logging.WARNING)
    # Only the console client exists until D-5; it refuses to run outside ENV=dev.
    ctx["email"] = ConsoleEmailClient(settings.env)


class WorkerSettings:
    functions: ClassVar = [send_email]
    on_startup = startup
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    # Job arguments hold codes; keep nothing once a job is done.
    keep_result = 0
