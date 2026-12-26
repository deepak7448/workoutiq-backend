"""Sign-up, password-reset and change-email codes (ARCHITECTURE §6.1 "OTP codes").

Codes are 6 digits from a CSPRNG; the database keeps only an HMAC bound to purpose and user. One live code per
user and purpose, 10-minute life, single use, 5 tries. Every failure answers the same 422 `code_invalid`.
Send limits live here; the callers apply the per-endpoint limits.
"""

import asyncio
import hmac
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Literal

import structlog
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.email import EmailClient, EmailMessage
from app.core.config import Settings
from app.core.errors import AppError
from app.core.logging import email_key, hash_for_logs
from app.core.messages import ErrorCode
from app.core.security import new_otp_code, otp_hmac
from app.models.auth import User
from app.repositories import codes
from app.services import rate_limit

Purpose = Literal["verify_email", "reset_password", "change_email"]

CODE_TTL = timedelta(minutes=10)
MAX_ATTEMPTS = 5
RESEND_COOLDOWN_S = 60
SENDS_PER_EMAIL_PER_HOUR = 5
SENDS_PER_IP_PER_HOUR = 20
# Endpoints that must not reveal whether an email has an account (or why a code failed) answer no sooner than
# this, so the slower paths (DB writes, queueing the email) can't be told apart by timing. Read at call time:
# the test suite sets it to 0 except in the timing tests.
NO_HINT_MIN_RESPONSE_S = 0.3

log = structlog.get_logger()


@asynccontextmanager
async def no_hint_floor() -> AsyncIterator[None]:
    started = time.monotonic()
    try:
        yield
    finally:
        await asyncio.sleep(max(0.0, NO_HINT_MIN_RESPONSE_S - (time.monotonic() - started)))


class OtpService:
    def __init__(self, session: AsyncSession, redis: Redis, email: EmailClient, settings: Settings) -> None:
        self.session = session
        self.redis = redis
        self.email = email
        self.settings = settings

    async def check_send_limits(self, email: str, purpose: Purpose, ip: str) -> None:
        """Keyed on the email, not the account, so the answer is the same whether it exists or not."""
        await self.check_email_limits(email, purpose)
        await rate_limit.enforce(self.redis, f"otp_ip:{ip}", SENDS_PER_IP_PER_HOUR, 3600)

    async def check_email_limits(self, email: str, purpose: Purpose) -> None:
        key = email_key(email, self.settings.log_hash_salt)
        await rate_limit.enforce(self.redis, f"otp_cooldown:{purpose}:{key}", 1, RESEND_COOLDOWN_S)
        await rate_limit.enforce(self.redis, f"otp_email:{key}", SENDS_PER_EMAIL_PER_HOUR, 3600)

    async def send(self, user: User, purpose: Purpose, new_email: str = "") -> None:
        """Replaces any unused code with a new one, commits, then emails it: to the account's address, or to
        the `new_email` it is for (the code then only works for that address)."""
        now = datetime.now(UTC)
        code = new_otp_code()
        await codes.invalidate_unused(self.session, user.id, purpose, now)
        await codes.add(
            self.session,
            user_id=user.id,
            purpose=purpose,
            code_hmac=self.code_hmac(purpose, user, code, new_email),
            expires_at=now + CODE_TTL,
        )
        await self.session.commit()
        message = EmailMessage(to=new_email or user.email, template=purpose, params={"code": code})
        await self.email.send(message)
        self.log("otp_sent", user, purpose)

    async def verify(self, user: User, purpose: Purpose, code: str, new_email: str = "") -> None:
        """Uses the newest code, or raises 422 `code_invalid` (wrong, expired, used,
        replaced, out of tries or for the other purpose: one answer, so nothing leaks)."""
        now = datetime.now(UTC)
        row = await codes.latest(self.session, user.id, purpose)
        if row is None:
            raise AppError(ErrorCode.CODE_INVALID)
        # The try is counted (and committed) before comparing, so parallel guesses can't pass the cap.
        attempts = await codes.claim_attempt(self.session, row.id, now, MAX_ATTEMPTS)
        await self.session.commit()
        if attempts is None:
            self.log("otp_refused", user, purpose)
            raise AppError(ErrorCode.CODE_INVALID)
        if not hmac.compare_digest(row.code_hmac, self.code_hmac(purpose, user, code, new_email)):
            self.log("otp_locked" if attempts >= MAX_ATTEMPTS else "otp_failed", user, purpose)
            raise AppError(ErrorCode.CODE_INVALID)
        if not await codes.use(self.session, row.id, now):
            raise AppError(ErrorCode.CODE_INVALID)  # a parallel request used it first
        self.log("otp_verified", user, purpose)

    def code_hmac(self, purpose: Purpose, user: User, code: str, new_email: str) -> bytes:
        subject = f"{user.id}:{new_email}" if new_email else str(user.id)
        return otp_hmac(self.settings.otp_pepper, purpose, subject, code)

    def log(self, event: str, user: User, purpose: Purpose) -> None:
        log.info(event, purpose=purpose, user=hash_for_logs(str(user.id), self.settings.log_hash_salt))
