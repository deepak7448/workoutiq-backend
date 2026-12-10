"""Email behind one small interface (provider still open: DECISIONS D-5).

The API never talks to a provider directly: `QueuedEmailClient` puts a `send_email` job on the arq queue and
the worker hands it to the real client, so a slow provider never slows a request and failed sends are retried.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import Literal, Protocol

from arq.connections import ArqRedis

Template = Literal["verify_email", "reset_password", "account_exists"]


@dataclass(frozen=True)
class EmailMessage:
    to: str
    template: Template
    params: dict[str, str]


class EmailClient(Protocol):
    async def send(self, message: EmailMessage) -> None: ...


class QueuedEmailClient:
    """Job arguments hold the address and the code, so a job that hasn't run by the time the code expires
    is dropped (`expires`) instead of lingering in Redis."""

    def __init__(self, redis: ArqRedis, expires: timedelta) -> None:
        self.redis = redis
        self.expires = expires

    async def send(self, message: EmailMessage) -> None:
        await self.redis.enqueue_job(
            "send_email", message.to, message.template, message.params, _expires=self.expires
        )


class ConsoleEmailClient:
    """Dev only: prints the email (codes included) to stdout instead of sending it. Settings refuse it in
    staging and prod, and it refuses anything but ENV=dev itself, so a code can't end up in shared logs."""

    def __init__(self, env: str) -> None:
        if env != "dev":
            raise RuntimeError(f"ConsoleEmailClient prints codes and runs only with ENV=dev, not {env}")

    async def send(self, message: EmailMessage) -> None:
        print(
            f"[console email] to={message.to} template={message.template} params={message.params}", flush=True
        )
