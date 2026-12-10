import asyncio
import email.message
from email import message_from_bytes
from email.policy import default
from typing import cast

from aiosmtpd.smtp import SMTP, Envelope, Session

from app.clients.email import EmailMessage


class FakeEmailClient:
    """Keeps sent emails in memory so tests can read the code."""

    def __init__(self) -> None:
        self.sent: list[EmailMessage] = []

    async def send(self, message: EmailMessage) -> None:
        self.sent.append(message)

    def last_code(self, to: str, template: str = "verify_email") -> str:
        for message in reversed(self.sent):
            if message.to == to and message.template == template:
                return message.params["code"]
        raise AssertionError(f"no {template} email to {to}")


class LocalSmtpInbox:
    """aiosmtpd handler: a mail server on localhost that keeps what it accepts. Set `rcpt_reply` or
    `data_reply` to make it refuse, and `delay_s` to make it slow."""

    def __init__(self) -> None:
        self.received: list[email.message.EmailMessage] = []
        self.rcpt_reply: str | None = None
        self.data_reply = "250 OK"
        self.delay_s = 0.0

    async def handle_RCPT(
        self, server: SMTP, session: Session, envelope: Envelope, address: str, options: list[str]
    ) -> str:
        if self.rcpt_reply:
            return self.rcpt_reply
        envelope.rcpt_tos.append(address)
        return "250 OK"

    async def handle_DATA(self, server: SMTP, session: Session, envelope: Envelope) -> str:
        await asyncio.sleep(self.delay_s)
        if self.data_reply.startswith("250"):
            self.received.append(message_from_bytes(cast(bytes, envelope.content), policy=default))
        return self.data_reply
