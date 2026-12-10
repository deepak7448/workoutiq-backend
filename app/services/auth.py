"""Register, verify, sign in, refresh, sign out, reset and change password (ARCHITECTURE §6, API §3)."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.email import EmailClient, EmailMessage
from app.core.config import Settings
from app.core.errors import AppError, field_error
from app.core.logging import email_key
from app.core.messages import ErrorCode, FieldError
from app.core.permissions import Role
from app.core.security import (
    DUMMY_PASSWORD_HASH,
    TokenError,
    decode_token,
    encode_token,
    hash_password,
    password_needs_rehash,
    sha256,
    verify_password,
)
from app.models.auth import User
from app.repositories import tokens, users
from app.schemas.auth import AdminSession, RegisterRequest, SignedIn, Tokens, VerifyEmailRequest
from app.services import audit, rate_limit
from app.services.otp import OtpService, no_hint_floor
from app.services.users import UsersService, plan_of, role_of

Client = Literal["mobile", "admin"]

# ARCHITECTURE §9. Per-email keys use a salted hash of the email.
LOGIN_PER_IP_AND_EMAIL = (5, 60)
LOGIN_PER_IP = (20, 3600)
# Failed sign-ins before a 15-minute pause: per IP + email, plus a looser per-email cap against guessing
# spread over many addresses. The pause still answers 401 `invalid_credentials` (no hint).
FAILURES_PER_IP_AND_EMAIL = (10, 3600)
FAILURES_PER_EMAIL = (50, 3600)
LOGIN_PAUSE_S = 15 * 60
# Two refreshes sent at once with the same token (app resumed, requests racing) are one person, not a stolen
# copy: within this window the second gets its own pair in the family instead of revoking it.
REFRESH_GRACE_S = 15
ACCOUNT_PER_IP = (5, 3600)  # register, forgot
# Code checks (verify email, reset). ARCHITECTURE §9 says 5/hour per IP; that would lock out a whole mobile
# carrier NAT after a few typos, so the IP limit matches the send limit; the per-email limits stop guessing
# across fresh codes (each code also dies after 5 tries).
VERIFY_PER_IP = (20, 3600)
VERIFY_PER_EMAIL = (10, 3600)
VERIFY_PER_EMAIL_PER_DAY = (30, 86400)


@dataclass(frozen=True)
class Caller:
    """The signed-in person behind a request."""

    user: User
    role: Role
    family_id: uuid.UUID


class AuthService:
    def __init__(self, session: AsyncSession, redis: Redis, email: EmailClient, settings: Settings) -> None:
        self.session = session
        self.redis = redis
        self.email = email
        self.settings = settings
        self.otp = OtpService(session, redis, email, settings)
        self.users = UsersService(session)

    def email_key(self, email: str) -> str:
        return email_key(email, self.settings.log_hash_salt)

    # --- sign-up ---

    async def register(self, data: RegisterRequest, ip: str) -> None:
        """Always the same 202, also for an email that already has an account (its owner gets a notice).
        The body was only checked: an unverified sign-up is just the email row. The password, profile and
        consents are stored on the code screen, so whoever holds the inbox gives them (ARCHITECTURE §6.1)."""
        async with no_hint_floor():
            await rate_limit.enforce(self.redis, f"register:{ip}", *ACCOUNT_PER_IP)
            await self.otp.check_send_limits(data.email, "verify_email", ip)
            user = await users.get_by_email(self.session, data.email)
            if user is None:
                user = await users.create(self.session, data.email)
            elif user.email_verified_at is not None or user.status != "active":
                await self.email.send(EmailMessage(to=user.email, template="account_exists", params={}))
                return
            await self.otp.send(user, "verify_email")

    async def resend_verification(self, email: str, ip: str) -> None:
        async with no_hint_floor():
            await self.otp.check_send_limits(email, "verify_email", ip)
            user = await users.get_by_email(self.session, email)
            if user and user.email_verified_at is None and user.status == "active":
                await self.otp.send(user, "verify_email")

    async def verify_email(self, data: VerifyEmailRequest, ip: str) -> SignedIn:
        async with no_hint_floor():
            user = await self.user_for_code(data.email, ip)
            if user.email_verified_at is not None:
                raise AppError(ErrorCode.CODE_INVALID)  # finished sign-ups change passwords by reset only
            await self.otp.verify(user, "verify_email", data.code)
            self.ensure_not_suspended(user)
            await self.finish_sign_up(user, data)
            return await self.sign_in(user)

    async def finish_sign_up(self, user: User, data: VerifyEmailRequest) -> None:
        now = datetime.now(UTC)
        await users.add_profile(self.session, user.id, data.full_name, data.date_of_birth)
        await users.add_consent(self.session, user.id, "terms", data.accepted.terms, now)
        await users.add_consent(self.session, user.id, "privacy_notice", data.accepted.privacy_notice, now)
        user.password_hash = await hash_password(data.password)
        user.email_verified_at = now

    async def user_for_code(self, email: str, ip: str) -> User:
        """Rate limits, then the account a code is for. Unknown and deleted accounts fail like a wrong
        code."""
        key = self.email_key(email)
        await rate_limit.enforce(self.redis, f"verify_ip:{ip}", *VERIFY_PER_IP)
        await rate_limit.enforce(self.redis, f"verify:{key}", *VERIFY_PER_EMAIL)
        await rate_limit.enforce(self.redis, f"verify_day:{key}", *VERIFY_PER_EMAIL_PER_DAY)
        user = await users.get_by_email(self.session, email)
        if user is None or user.status == "deleted":
            raise AppError(ErrorCode.CODE_INVALID)
        return user

    # --- sign-in ---

    async def login(self, email: str, password: str, ip: str) -> SignedIn:
        return await self.sign_in(await self.check_password(email, password, ip))

    async def admin_login(self, email: str, password: str, ip: str) -> tuple[AdminSession, Tokens]:
        user = await self.check_password(email, password, ip)
        if user.staff_role is None:
            raise AppError(ErrorCode.NOT_STAFF)
        tokens = await self.start_session(user, "admin")
        me = await self.users.me(user.id)
        session = AdminSession(
            user_id=user.id, email=user.email, name=me.profile.full_name or user.email, role=me.role
        )
        return session, tokens

    async def check_password(self, email: str, password: str, ip: str) -> User:
        """Unknown email, wrong password, a pause, a deleted account and an unfinished sign-up (no password
        yet) all give the same 401; nothing is sent, so signing in can't keep a sign-up code alive."""
        key = self.email_key(email)
        await rate_limit.enforce(self.redis, f"login:{ip}:{key}", *LOGIN_PER_IP_AND_EMAIL)
        await rate_limit.enforce(self.redis, f"login:{ip}", *LOGIN_PER_IP)
        user = await users.get_by_email(self.session, email)
        stored_hash = user.password_hash if user and user.password_hash else DUMMY_PASSWORD_HASH
        # Always run Argon2, so an unknown email takes as long as a wrong password.
        password_ok = await verify_password(stored_hash, password)
        paused = await self.redis.exists(f"login_pause:{ip}:{key}", f"login_pause:{key}")
        if user is None or not password_ok or paused or user.status == "deleted":
            await self.count_failure(email, ip)
            raise AppError(ErrorCode.INVALID_CREDENTIALS)
        self.ensure_not_suspended(user)
        if user.password_hash and password_needs_rehash(user.password_hash):
            user.password_hash = await hash_password(password)
        return user

    async def count_failure(self, email: str, ip: str) -> None:
        """Records a failed sign-in per IP+email and per email; reaching a limit starts a 15-minute pause, and
        every further failure while the window is full starts it again, so continued guessing extends it."""
        key = self.email_key(email)
        windows = (
            (f"login_fail:{ip}:{key}", f"login_pause:{ip}:{key}", FAILURES_PER_IP_AND_EMAIL),
            (f"login_fail:{key}", f"login_pause:{key}", FAILURES_PER_EMAIL),
        )
        for counter, pause, (limit, window_s) in windows:
            if await rate_limit.failures_reached(self.redis, counter, limit, window_s):
                await self.redis.set(pause, 1, ex=LOGIN_PAUSE_S)

    # --- tokens ---

    async def sign_in(self, user: User) -> SignedIn:
        tokens = await self.start_session(user, "mobile")
        return SignedIn(user=await self.users.me(user.id), tokens=tokens)

    async def start_session(self, user: User, client: Client, family_id: uuid.UUID | None = None) -> Tokens:
        """Issues an access + refresh pair (a new family unless rotating) and commits."""
        family_id = family_id or uuid.uuid4()
        key, issuer = self.settings.signing_key, self.settings.token_issuer
        access_token, _ = encode_token(
            key,
            "access",
            issuer=issuer,
            sub=user.id,
            family_id=family_id,
            ttl=timedelta(seconds=self.settings.access_token_ttl_s),
            extra={"role": role_of(user), "plan": plan_of(user)},
        )
        refresh_ttl = timedelta(days=self.settings.refresh_token_ttl_days)
        refresh_token, jti = encode_token(
            key, "refresh", issuer=issuer, sub=user.id, family_id=family_id, ttl=refresh_ttl
        )
        await tokens.add(
            self.session,
            user_id=user.id,
            family_id=family_id,
            jti_hash=sha256(jti),
            client=client,
            expires_at=datetime.now(UTC) + refresh_ttl,
        )
        await self.session.commit()
        return Tokens(
            access_token=access_token,
            access_expires_in=self.settings.access_token_ttl_s,
            refresh_token=refresh_token,
        )

    async def refresh(self, refresh_token: str) -> Tokens:
        """Rotation: the old token is used up and a new pair joins its family. Presenting a used token again
        after the grace window, or a revoked one, revokes the whole family (a stolen copy is the likely
        reason)."""
        claims = self.decode(refresh_token, "refresh")
        jti_hash = sha256(claims["jti"])
        now = datetime.now(UTC)
        row = await tokens.use(self.session, jti_hash, now, timedelta(seconds=REFRESH_GRACE_S))
        if row is None:
            seen = await tokens.get(self.session, jti_hash)
            if seen and (seen.used_at or seen.revoked_at):
                await tokens.revoke_family(self.session, seen.family_id, now)
                await self.session.commit()
                await self.block_families({seen.family_id})
                raise AppError(ErrorCode.TOKEN_REUSED)
            raise AppError(ErrorCode.UNAUTHENTICATED)
        user = await users.get_by_id(self.session, row.user_id)
        if user is None or user.status == "deleted":
            raise AppError(ErrorCode.UNAUTHENTICATED)
        self.ensure_not_suspended(user)
        return await self.start_session(user, cast(Client, row.client), row.family_id)

    async def authenticate(self, access_token: str) -> Caller:
        """Every signed-in request: the account is re-read and the sign-in checked against the revoked list,
        so sign-out, password changes, suspension and role changes apply at once."""
        claims = self.decode(access_token, "access")
        family_id = uuid.UUID(claims["fam"])
        if await self.redis.exists(revoked_key(family_id)):
            raise AppError(ErrorCode.UNAUTHENTICATED)
        user = await users.get_by_id(self.session, uuid.UUID(claims["sub"]))
        if user is None or user.status == "deleted":
            raise AppError(ErrorCode.UNAUTHENTICATED)
        self.ensure_not_suspended(user)
        await self.users.touch_active(user)
        return Caller(user=user, role=role_of(user), family_id=family_id)

    def decode(
        self, token: str, token_type: Literal["access", "refresh"], *, verify_exp: bool = True
    ) -> dict[str, Any]:
        try:
            return decode_token(
                self.settings.jwt_keys,
                token,
                token_type,
                issuer=self.settings.token_issuer,
                verify_exp=verify_exp,
            )
        except TokenError as exc:
            code = ErrorCode.TOKEN_EXPIRED if exc.reason == "expired" else ErrorCode.UNAUTHENTICATED
            raise AppError(code) from exc

    async def logout(self, access_token: str) -> None:
        """Works with an expired access token too (signature, issuer and type still checked): signing out
        must not fail just because the app was idle."""
        family_id = uuid.UUID(self.decode(access_token, "access", verify_exp=False)["fam"])
        await tokens.revoke_family(self.session, family_id, datetime.now(UTC))
        await self.session.commit()
        await self.block_families({family_id})

    async def block_families(self, family_ids: set[uuid.UUID]) -> None:
        """Access tokens of these sign-ins stop working now, not when they expire. The mark only needs to
        outlive the longest access token."""
        if not family_ids:
            return
        async with self.redis.pipeline(transaction=False) as pipe:
            for family_id in family_ids:
                pipe.set(revoked_key(family_id), 1, ex=self.settings.access_token_ttl_s)
            await pipe.execute()

    async def end_sessions(self, user: User, keep_family: uuid.UUID | None = None) -> None:
        """Revokes every sign-in of the user (but `keep_family`): for reset, password change and, in phase
        9, suspension."""
        families = await tokens.revoke_all(self.session, user.id, datetime.now(UTC), keep_family=keep_family)
        await self.session.commit()
        await self.block_families(families)

    # --- passwords ---

    async def forgot_password(self, email: str, ip: str) -> None:
        """Always the same 202 in about the same time, whether or not the email has an account."""
        async with no_hint_floor():
            await rate_limit.enforce(self.redis, f"forgot:{ip}", *ACCOUNT_PER_IP)
            await self.otp.check_send_limits(email, "reset_password", ip)
            user = await users.get_by_email(self.session, email)
            # An unfinished sign-up has no password to reset; it finishes through register or resend.
            if user and user.status == "active" and user.email_verified_at is not None:
                await self.otp.send(user, "reset_password")

    async def reset_password(self, email: str, code: str, new_password: str, ip: str) -> None:
        async with no_hint_floor():
            user = await self.user_for_code(email, ip)
            await self.otp.verify(user, "reset_password", code)
            self.ensure_not_suspended(user)
            user.password_hash = await hash_password(new_password)
            await self.audit_self(user, "password.reset")
            await self.end_sessions(user)

    async def change_password(
        self, caller: Caller, current_password: str, new_password: str, ip: str
    ) -> None:
        user = caller.user
        if not user.password_hash or not await verify_password(user.password_hash, current_password):
            # Counts like a failed sign-in, so a stolen session can't guess the password here instead.
            await self.count_failure(user.email, ip)
            raise field_error("current_password", FieldError.PASSWORD_WRONG)
        user.password_hash = await hash_password(new_password)
        await self.audit_self(user, "password.change")
        # Other devices sign in again; this one keeps its session.
        await self.end_sessions(user, keep_family=caller.family_id)

    # --- helpers ---

    @staticmethod
    def ensure_not_suspended(user: User) -> None:
        if user.status == "suspended":
            raise AppError(ErrorCode.ACCOUNT_SUSPENDED)

    async def audit_self(self, user: User, action: str) -> None:
        await audit.record(
            self.session,
            actor_user_id=user.id,
            actor_role=role_of(user),
            action=action,
            target_type="user",
            target_id=str(user.id),
        )


def revoked_key(family_id: uuid.UUID) -> str:
    return f"revoked_fam:{family_id}"
