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


class MemoryStorage:
    """The `Storage` interface in memory. A "presigned" link is only a readable marker: tests put the file
    with `write`, as the phone's PUT would."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    async def presign_put(self, key: str, content_type: str, size: int, expires_s: int) -> str:
        return f"memory://put/{key}?type={content_type}&size={size}&expires={expires_s}"

    async def presign_get(self, key: str, content_type: str, expires_s: int) -> str:
        return f"memory://get/{key}?type={content_type}&expires={expires_s}"

    async def size_of(self, key: str) -> int | None:
        data = self.objects.get(key)
        return None if data is None else len(data)

    async def read(self, key: str) -> bytes:
        return self.objects[key]

    async def write(self, key: str, data: bytes, content_type: str) -> None:
        self.objects[key] = data

    async def delete(self, *keys: str) -> None:
        for key in keys:
            self.objects.pop(key, None)


# The anti-virus test file (eicar.org): harmless text that every scanner flags.
EICAR = rb"X5O!P%@AP[4\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
