"""Email behind one small interface: provider-neutral SMTP (DECISIONS D-5; provider and copy still open).

The API never talks to a mail server: `QueuedEmailClient` puts a `send_email` job on the arq queue and the
worker hands it to the client chosen at its startup (`email_client`), so a slow server never slows a request
and failed sends are retried.
"""

import email.message
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, Protocol

import aiosmtplib
import jinja2
from arq.connections import ArqRedis

from app.core.config import Settings

Template = Literal["verify_email", "reset_password", "account_exists", "new_sign_in"]


@dataclass(frozen=True)
class EmailMessage:
    to: str
    template: Template
    params: dict[str, str]


class EmailClient(Protocol):
    async def send(self, message: EmailMessage) -> None: ...


# Network and server trouble that can pass (4xx, timeouts, refused connections): worth another try.
# TimeoutError is also asyncio.TimeoutError.
TEMPORARY_FAILURES = (aiosmtplib.SMTPException, OSError, TimeoutError)


class EmailRejected(Exception):
    """The server refused the email for good (5xx): sending it again would only be refused again. Carries
    the reply code only; the server's text can quote the address."""

    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.code = code


# English only for now; a Hindi copy would sit next to each file as `<template>.hi.html` / `.hi.txt`.
# The copy is interim (D-5 copy, content-curator).
TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "templates" / "email"
CLIENT_NAMES = {"mobile": "the app", "admin": "the admin site"}


def utc_time(instant: str) -> str:
    """'2026-12-10T14:05+00:00' -> '10 Dec 2026, 14:05 UTC'."""
    moment = datetime.fromisoformat(instant).astimezone(UTC)
    return f"{moment.day} {moment:%b %Y, %H:%M} UTC"


# StrictUndefined: a missing param fails the send instead of mailing a blank code.
templates = jinja2.Environment(
    loader=jinja2.FileSystemLoader(TEMPLATE_DIR),
    autoescape=jinja2.select_autoescape(["html"]),
    undefined=jinja2.StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)
templates.filters["utc_time"] = utc_time
templates.filters["client_name"] = CLIENT_NAMES.__getitem__


@dataclass(frozen=True)
class RenderedEmail:
    subject: str
    text: str
    html: str


def render(message: EmailMessage, settings: Settings) -> RenderedEmail:
    context = {**message.params, "app_url": settings.app_public_url, "logo_url": settings.email_logo_url}
    # The HTML template also sets the subject, so it is rendered once, as a module.
    page = templates.get_template(f"{message.template}.html").make_module(context)
    text = templates.get_template(f"{message.template}.txt").render(context)
    return RenderedEmail(subject=str(vars(page)["subject"]), text=text.strip() + "\n", html=str(page))


def to_mime(sender: str, to: str, rendered: RenderedEmail) -> email.message.EmailMessage:
    """multipart/alternative: the plain text first, the HTML as the preferred part."""
    mime = email.message.EmailMessage()
    mime["From"] = sender
    mime["To"] = to
    mime["Subject"] = rendered.subject
    mime.set_content(rendered.text)
    mime.add_alternative(rendered.html, subtype="html")
    return mime


class SmtpEmail:
    def __init__(self, settings: Settings) -> None:
        # Settings validation makes sure SMTP_HOST and SMTP_FROM are set when EMAIL_BACKEND=smtp.
        assert settings.smtp_from is not None  # noqa: S101
        self.settings = settings
        self.sender = settings.smtp_from

    async def send(self, message: EmailMessage) -> None:
        settings = self.settings
        password = settings.smtp_password.get_secret_value() if settings.smtp_password else None
        try:
            # Certificates are always verified (aiosmtplib's default); only SMTP_SECURITY=none, refused
            # outside dev and test, skips TLS altogether.
            await aiosmtplib.send(
                to_mime(self.sender, message.to, render(message, settings)),
                hostname=settings.smtp_host,
                port=settings.smtp_port,
                username=settings.smtp_username,
                password=password,
                use_tls=settings.smtp_security == "tls",
                start_tls=settings.smtp_security == "starttls",
                timeout=settings.smtp_timeout_s,
            )
        except aiosmtplib.SMTPResponseException as exc:
            if exc.code >= 500:
                raise EmailRejected(exc.code) from None
            raise
        except aiosmtplib.SMTPRecipientsRefused as exc:
            # One recipient per email, so its code is the answer.
            code = exc.recipients[0].code
            if code >= 500:
                raise EmailRejected(code) from None
            raise


class ConsoleEmail:
    """Dev only: prints the email (codes included) to stdout instead of sending it. Settings refuse it in
    staging and prod, and it refuses anything but ENV=dev itself, so a code can't end up in shared logs."""

    def __init__(self, settings: Settings) -> None:
        if settings.env != "dev":
            raise RuntimeError(f"ConsoleEmail prints codes and runs only with ENV=dev, not {settings.env}")
        self.settings = settings

    async def send(self, message: EmailMessage) -> None:
        rendered = render(message, self.settings)
        print(f"[console email] to={message.to} subject={rendered.subject}\n{rendered.text}", flush=True)


def email_client(settings: Settings) -> EmailClient:
    if settings.email_backend == "smtp":
        return SmtpEmail(settings)
    return ConsoleEmail(settings)


# Its own queue and worker (app/worker/main.py), so emails never wait behind other jobs.
EMAIL_QUEUE = "arq:email"


class QueuedEmailClient:
    """Job arguments hold the address and the code, so a job that hasn't run by the time the code expires
    is dropped (`expires`) instead of lingering in Redis. Retries don't extend that."""

    def __init__(self, redis: ArqRedis, expires: timedelta) -> None:
        self.redis = redis
        self.expires = expires

    async def send(self, message: EmailMessage) -> None:
        await self.redis.enqueue_job(
            "send_email",
            message.to,
            message.template,
            message.params,
            _expires=self.expires,
            _queue_name=EMAIL_QUEUE,
        )
