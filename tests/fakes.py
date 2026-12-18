import asyncio
import email.message
from collections.abc import AsyncGenerator
from email import message_from_bytes
from email.policy import default
from pathlib import Path
from typing import cast

from aiosmtpd.smtp import SMTP, Envelope, Session

from app.clients.ai import FakeAI, Message, Usage
from app.clients.app_store import AppStoreNotice
from app.clients.email import EmailMessage
from app.clients.google_id import GoogleAccount, GoogleRefused, GoogleUnavailable
from app.clients.stores import Environment, NotificationRefused, StorePurchase, StoreUnavailable
from app.services.google_sign_in import challenge_of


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

    async def write_file(self, key: str, path: Path, content_type: str) -> None:
        self.objects[key] = await asyncio.to_thread(path.read_bytes)

    async def delete(self, *keys: str) -> None:
        for key in keys:
            self.objects.pop(key, None)

    async def delete_prefix(self, prefix: str) -> None:
        await self.delete(*[key for key in self.objects if key.startswith(prefix)])


# The anti-virus test file (eicar.org): harmless text that every scanner flags.
EICAR = rb"X5O!P%@AP[4\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"


class RecordingAI(FakeAI):
    """FakeAI that keeps every (messages, max_tokens) it was sent, for tests about the prompt."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[Message], int]] = []

    def stream(self, messages: list[Message], max_tokens: int) -> AsyncGenerator[str | Usage]:
        self.calls.append((messages, max_tokens))
        return super().stream(messages, max_tokens)


class FakeGoogle:
    """The GoogleSignIn interface in memory: a test says whose each of Google's codes is."""

    def __init__(self) -> None:
        self.accounts: dict[str, GoogleAccount] = {}
        self.down = False
        self.challenge = ""

    def page(self, state: str, challenge: str) -> str:
        self.challenge = challenge
        return f"https://google.test/page?state={state}"

    async def account(self, code: str, verifier: str) -> GoogleAccount:
        if self.down:
            raise GoogleUnavailable
        if code not in self.accounts or challenge_of(verifier) != self.challenge:
            raise GoogleRefused
        return self.accounts[code]


class FakePlayBilling:
    """The PlayBilling interface in memory: a test says what Google's server reports for each purchase token
    (`purchases`), and which Authorization header a genuine push carries."""

    package_name = "com.example.workoutiq"
    genuine_push = "Bearer genuine-google-oidc-token"

    def __init__(self) -> None:
        self.purchases: dict[str, StorePurchase] = {}
        self.down = False

    async def fetch(self, purchase_token: str) -> StorePurchase | None:
        if self.down:
            raise StoreUnavailable
        return self.purchases.get(purchase_token)

    async def check_push(self, authorization: str | None) -> None:
        if authorization != self.genuine_push:
            raise NotificationRefused


class FakeAppStore:
    """The AppStore interface in memory: `transactions` maps a signed transaction to its
    originalTransactionId, `purchases` an originalTransactionId to what Apple's server reports, `notices` a
    signed payload to the notification it carries (anything else counts as forged)."""

    def __init__(self) -> None:
        self.transactions: dict[str, str] = {}
        self.purchases: dict[str, StorePurchase] = {}
        self.notices: dict[str, AppStoreNotice] = {}
        self.down = False

    async def purchase_of(self, signed_transaction: str) -> tuple[str, StorePurchase] | None:
        original_id = self.transactions.get(signed_transaction)
        purchase = await self.fetch(original_id, "sandbox") if original_id else None
        return (original_id, purchase) if original_id and purchase else None

    async def fetch(self, original_transaction_id: str, environment: Environment) -> StorePurchase | None:
        if self.down:
            raise StoreUnavailable
        return self.purchases.get(original_transaction_id)

    async def notice_of(self, signed_payload: str) -> AppStoreNotice:
        if signed_payload not in self.notices:
            raise NotificationRefused
        return self.notices[signed_payload]
