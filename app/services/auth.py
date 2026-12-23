"""Register, verify, sign in, refresh, sign out; reset and change password, change email (ARCHITECTURE §6)."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, Literal, NoReturn, cast, get_args

import structlog
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.email import EmailClient, EmailMessage
from app.clients.storage import Storage
from app.core.config import Settings
from app.core.errors import AppError, field_error, rate_limited
from app.core.logging import email_key, hash_for_logs
from app.core.messages import ErrorCode, FieldError
from app.core.permissions import Role
from app.core.security import (
    DUMMY_PASSWORD_HASH,
    TokenError,
    decode_token,
    encode_token,
    hash_password,
    next_refresh_jti,
    password_needs_rehash,
    sha256,
    verify_password,
)
from app.models.auth import RefreshToken, User
from app.repositories import codes, identities, tokens, users
from app.schemas.auth import AdminSession, RegisterRequest, SignedIn, SignUpTerms, Tokens, VerifyEmailRequest
from app.services import audit, rate_limit
from app.services.meta import MetaService
from app.services.otp import OtpService, no_hint_floor
from app.services.users import UsersService, role_of

Client = Literal["mobile", "admin"]
log = structlog.get_logger()

# ARCHITECTURE §9. Per-email keys use a salted hash of the email.
LOGIN_PER_IP_AND_EMAIL = (5, 60)
LOGIN_PER_IP = (20, 3600)
# Failed sign-ins before a 15-minute pause: per IP + email, plus a looser per-email cap against guessing
# spread over many addresses. The pause still answers 401 `invalid_credentials` (no hint).
FAILURES_PER_IP_AND_EMAIL = (10, 3600)
FAILURES_PER_EMAIL = (50, 3600)
LOGIN_PAUSE_S = 15 * 60
# Two refreshes sent at once with the same token (app resumed, requests racing) are one person, not a stolen
# copy: within this window after a rotation, the replaced token still gets the new pair.
REFRESH_GRACE_S = 15
# Why a sign-in's access tokens stopped (the Redis `revoked_fam:{fam}` value).
REPLACED = "replaced"
REVOKED = "revoked"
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
    client: Client  # where this sign-in happened; staff permissions need "admin" (user decision 2026-12-10)


def has_ended(row: RefreshToken, now: datetime) -> bool:
    """Signed out, ended by the server, or past its end (the staff idle limit is checked apart)."""
    return row.revoked_at is not None or row.expires_at <= now


class AuthService:
    def __init__(
        self,
        session: AsyncSession,
        redis: Redis,
        email: EmailClient,
        settings: Settings,
        meta: MetaService,
        storage: Storage,
    ) -> None:
        self.session = session
        self.redis = redis
        self.email = email
        self.settings = settings
        self.otp = OtpService(session, redis, email, settings)
        self.users = UsersService(session, storage, meta)
        self.meta = meta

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
        user.password_hash = await hash_password(data.password)
        await self.confirm_sign_up(user, data)

    async def confirm_sign_up(self, user: User, data: SignUpTerms) -> None:
        """The person reads this inbox and accepted the terms: the account exists from here on."""
        now = datetime.now(UTC)
        await users.add_profile(self.session, user.id, data.full_name, data.date_of_birth)
        await users.add_consent(self.session, user.id, "terms", data.accepted.terms, now)
        await users.add_consent(self.session, user.id, "privacy_notice", data.accepted.privacy_notice, now)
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
        tokens = await self.sign_in_on(user, "admin")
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
        paused = await self.pause_left(email, ip)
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
        tokens = await self.sign_in_on(user, "mobile")
        return SignedIn(user=await self.users.me(user.id), tokens=tokens)

    async def sign_in_on(self, user: User, client: Client) -> Tokens:
        """One device at a time, any client: a sign-in replaces the other device's session. That device's
        access tokens stop at once, its refresh answers `session_replaced`, and the owner gets an email."""
        new_tokens, replaced = await self.start_session(user, client)
        if replaced:
            self.log_sign_in_end(user.id, "replaced")
            await self.block_families({replaced}, REPLACED)
            # The worker has no database: the name ("the app") goes in the job, already validated.
            client_names = await self.meta.client_names()
            await self.send_quietly(
                EmailMessage(
                    to=user.email,
                    template="new_sign_in",
                    params={
                        "client_name": getattr(client_names, client),
                        "signed_in_at": datetime.now(UTC).isoformat(timespec="minutes"),
                    },
                )
            )
        return new_tokens

    async def start_session(
        self, user: User, client: Client, continuing: uuid.UUID | None = None
    ) -> tuple[Tokens, uuid.UUID | None]:
        """A new family in the user's one row. Returns the tokens and the family it replaced, if live.

        `continuing` is the caller's own sign-in on a password change. It is checked here, under the lock and
        after the slow password hash, so a sign-out, an idle end or a sign-in elsewhere that came first wins:
        401 and nothing is saved, the new password included. A staff sign-in keeps its end (12 h from login);
        a phone one gets a fresh 30 days, as at sign-in."""
        now = datetime.now(UTC)
        old = await tokens.lock(self.session, user.id)
        live = old if old is not None and not has_ended(old, now) else None
        if continuing is not None and (
            live is None or live.family_id != continuing or self.is_idle(live, self.idle_cutoff(now))
        ):
            await self.session.rollback()
            raise AppError(ErrorCode.UNAUTHENTICATED)
        if continuing is not None and live is not None and client == "admin":
            ends_at = live.expires_at
        else:
            ends_at = now + self.session_life(client)
        family_id = uuid.uuid4()
        new_tokens, jti = self.token_pair(user, family_id, client, ends_at)
        await tokens.start(
            self.session,
            user_id=user.id,
            family_id=family_id,
            client=client,
            token_hash=sha256(jti),
            expires_at=ends_at,
            now=now,
        )
        await self.session.commit()
        return new_tokens, live.family_id if live is not None else None

    def session_life(self, client: Client) -> timedelta:
        if client == "admin":
            return timedelta(hours=self.settings.admin_refresh_token_ttl_hours)
        return timedelta(days=self.settings.refresh_token_ttl_days)

    async def refresh(self, refresh_token: str) -> Tokens:
        """Rotation in place on the user's one row. A token the row doesn't accept is either from a sign-in a
        newer one replaced (`session_replaced`, not theft), from an ended sign-in (`unauthenticated`), from a
        staff sign-in idle too long (it ends, `token_expired`), or a used copy of the live sign-in's token
        (theft: the sign-in ends, `token_reused`)."""
        claims = self.decode(refresh_token, "refresh")
        user_id, family_id = uuid.UUID(claims["sub"]), uuid.UUID(claims["fam"])
        next_jti = next_refresh_jti(self.settings.signing_key, claims["jti"])
        now = datetime.now(UTC)
        admin_used_since = self.idle_cutoff(now)
        row = await tokens.rotate(
            self.session,
            user_id=user_id,
            family_id=family_id,
            presented=sha256(claims["jti"]),
            next_hash=sha256(next_jti),
            now=now,
            grace=timedelta(seconds=REFRESH_GRACE_S),
            admin_used_since=admin_used_since,
        )
        if row is None:
            await self.refuse_refresh(user_id, family_id, now, admin_used_since)
        user = await users.get_by_id(self.session, user_id)
        if user is None or user.status == "deleted":
            raise AppError(ErrorCode.UNAUTHENTICATED)
        self.ensure_not_suspended(user)
        await self.session.commit()
        new_tokens, _ = self.token_pair(user, family_id, cast(Client, row.client), row.expires_at, next_jti)
        return new_tokens

    def idle_cutoff(self, now: datetime) -> datetime:
        """A staff sign-in last used before this has been idle too long."""
        return now - timedelta(minutes=self.settings.admin_idle_minutes)

    @staticmethod
    def is_idle(row: RefreshToken, cutoff: datetime) -> bool:
        return row.client == "admin" and row.last_used_at < cutoff

    def log_sign_in_end(self, user_id: uuid.UUID, reason: Literal["idle", "reused", "replaced"]) -> None:
        """Something to alert on, above all for staff accounts. No token, email or IP."""
        user = hash_for_logs(str(user_id), self.settings.log_hash_salt)
        log.info("sign_in_ended", reason=reason, user=user)

    async def refuse_refresh(
        self, user_id: uuid.UUID, family_id: uuid.UUID, now: datetime, admin_used_since: datetime
    ) -> NoReturn:
        """The live sign-in ends either way: an idle staff sign-in (`token_expired`, like the 12 h end), or
        a used copy of its token (`token_reused`)."""
        row = await tokens.get(self.session, user_id)
        if row is not None and row.family_id != family_id:
            raise AppError(ErrorCode.SESSION_REPLACED)
        if row is None or has_ended(row, now):
            raise AppError(ErrorCode.UNAUTHENTICATED)
        idle = self.is_idle(row, admin_used_since)
        await tokens.revoke(self.session, user_id, now, family_id)
        await self.session.commit()
        self.log_sign_in_end(user_id, "idle" if idle else "reused")
        await self.block_families({family_id}, REVOKED)
        raise AppError(ErrorCode.TOKEN_EXPIRED if idle else ErrorCode.TOKEN_REUSED)

    def token_pair(
        self, user: User, family_id: uuid.UUID, client: Client, ends_at: datetime, jti: str | None = None
    ) -> tuple[Tokens, str]:
        """Returns the pair and the refresh token's jti. Neither token outlives the sign-in's end: refreshing
        doesn't extend it, and the last access token stops with it."""
        left = ends_at - datetime.now(UTC)
        access_life = min(timedelta(seconds=self.settings.access_token_ttl_s), left)
        key, issuer = self.settings.signing_key, self.settings.token_issuer
        encode = partial(encode_token, key, issuer=issuer, sub=user.id, family_id=family_id)
        refresh_token, jti = encode("refresh", ttl=left, jti=jti)
        access_token, _ = encode("access", ttl=access_life, extra={"role": role_of(user), "cli": client})
        pair = Tokens(
            access_token=access_token,
            access_expires_in=int(access_life.total_seconds()),
            refresh_token=refresh_token,
            refresh_expires_in=int(left.total_seconds()),
        )
        return pair, jti

    async def authenticate(self, access_token: str) -> Caller:
        """Every signed-in request: the account is re-read and the sign-in checked against the revoked list,
        so sign-out, password changes, suspension and role changes apply at once."""
        claims = self.decode(access_token, "access")
        client = cast(Client, claims.get("cli"))  # checked on the next line
        if client not in get_args(Client):
            raise AppError(ErrorCode.UNAUTHENTICATED)  # a token from before the claim: the phone refreshes
        family_id = uuid.UUID(claims["fam"])
        ended = await self.redis.get(revoked_key(family_id))
        if ended is not None:
            raise AppError(
                ErrorCode.SESSION_REPLACED if ended == REPLACED.encode() else ErrorCode.UNAUTHENTICATED
            )
        user = await users.get_by_id(self.session, uuid.UUID(claims["sub"]))
        if user is None or user.status == "deleted":
            raise AppError(ErrorCode.UNAUTHENTICATED)
        self.ensure_not_suspended(user)
        await self.users.touch_active(user)
        return Caller(user=user, role=role_of(user), family_id=family_id, client=client)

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
        claims = self.decode(access_token, "access", verify_exp=False)
        family_id = uuid.UUID(claims["fam"])
        # Only if it is still the user's sign-in: a replaced device signing out leaves the new one alone.
        await tokens.revoke(self.session, uuid.UUID(claims["sub"]), datetime.now(UTC), family_id)
        await self.session.commit()
        await self.block_families({family_id}, REVOKED)

    async def block_families(self, family_ids: set[uuid.UUID], reason: str) -> None:
        """Access tokens of these sign-ins stop working now, not when they expire; `reason` tells the phone
        why (REPLACED → `session_replaced`). The mark only needs to outlive the longest access token.

        Runs after the database commit, so a Redis outage can't undo a sign-in, sign-out or password change
        half way: the sign-in is already ended in the database (its refresh fails), and only its access
        tokens live on for at most their 15 minutes. That is logged, not answered with a 500."""
        try:
            async with self.redis.pipeline(transaction=False) as pipe:
                for family_id in family_ids:
                    pipe.set(revoked_key(family_id), reason, ex=self.settings.access_token_ttl_s)
                await pipe.execute()
        except RedisError as exc:
            log.warning("family_block_failed", reason=reason, error_type=type(exc).__name__)

    async def send_quietly(self, message: EmailMessage) -> None:
        """For notices only (never codes): a queue outage must not fail the sign-in that triggered it."""
        try:
            await self.email.send(message)
        except RedisError as exc:
            log.warning("email_not_queued", template=message.template, error_type=type(exc).__name__)

    async def end_session(self, user: User) -> None:
        """Ends the user's sign-in: for password reset and, in phase 9, suspension."""
        family_id = await tokens.revoke(self.session, user.id, datetime.now(UTC))
        await self.session.commit()
        if family_id:
            await self.block_families({family_id}, REVOKED)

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
            await self.end_session(user)

    async def change_password(
        self, caller: Caller, current_password: str, new_password: str, ip: str
    ) -> Tokens:
        """This device stays signed in with a new pair of the same client; the old family is blocked, so a
        stolen copy of the old tokens stops working too. Only while the caller's sign-in is still live: an
        access token outlives its sign-in by up to 15 min and must not start it again (start_session)."""
        user = caller.user
        await self.check_own_password(user, current_password, ip, "current_password")
        user.password_hash = await hash_password(new_password)
        await self.audit_self(user, "password.change")
        # start_session goes on only when the sign-in it replaces is the caller's own.
        new_tokens, _ = await self.start_session(user, caller.client, continuing=caller.family_id)
        await self.block_families({caller.family_id}, REVOKED)
        return new_tokens

    # --- email ---

    async def request_email_change(self, user: User, new_email: str, password: str, ip: str) -> None:
        """Sends a code to the new address; nothing changes until it is entered. The answer is the same when
        another account has the address (its owner gets a notice), so this can't test who has an account."""
        await self.check_own_password(user, password, ip, "password")
        if new_email == user.email.lower():
            raise field_error("new_email", FieldError.ALREADY_USED)
        async with no_hint_floor():
            await self.otp.check_send_limits(new_email, "change_email", ip)
            other = await users.get_by_email(self.session, new_email)
            if other is None or users.is_unfinished_sign_up(other):
                await self.otp.send(user, "change_email", new_email)
            else:
                await self.email.send(EmailMessage(to=other.email, template="account_exists", params={}))

    async def confirm_email_change(self, user: User, new_email: str, code: str, ip: str) -> None:
        """The right code moves the account to the new address; this device stays signed in. The old address
        is told; a reset code already sent to it and its Google account stop working."""
        async with no_hint_floor():
            await rate_limit.enforce(self.redis, f"verify_ip:{ip}", *VERIFY_PER_IP)
            await rate_limit.enforce(self.redis, f"change_email:{user.id}", *VERIFY_PER_EMAIL)
            await self.otp.verify(user, "change_email", code, new_email)
            old_email, now = user.email, datetime.now(UTC)
            if not await users.change_email(self.session, user, new_email, now):
                raise AppError(ErrorCode.CODE_INVALID)
            await codes.invalidate_unused(self.session, user.id, "reset_password", now)
            await identities.unlink_all(self.session, user.id)
            await self.audit_self(user, "email.change")
            contact = await self.meta.grievance_contact()
            await self.session.commit()
            params = {"support_email": contact.email if contact else ""}
            await self.send_quietly(EmailMessage(to=old_email, template="email_changed", params=params))

    async def check_own_password(self, user: User, password: str | None, ip: str, field: str) -> None:
        """A signed-in person confirming it is them (password or email change, account deletion). A wrong one
        counts like a failed sign-in. While sign-in is paused for this email the password isn't checked at
        all: 429 until the pause ends (user decision 2026-12-12), so a stolen session can't guess it here
        instead, and the right one doesn't extend the pause."""
        if password is None:
            raise field_error(field, FieldError.FIELD_REQUIRED)
        wait_s = await self.pause_left(user.email, ip)
        if wait_s:
            raise rate_limited(wait_s)
        if not user.password_hash or not await verify_password(user.password_hash, password):
            await self.count_failure(user.email, ip)
            raise field_error(field, FieldError.PASSWORD_WRONG)

    async def pause_left(self, email: str, ip: str) -> int:
        """Seconds until sign-in for this email (from this network, or from any) is allowed again; 0 if it
        isn't paused."""
        key = self.email_key(email)
        async with self.redis.pipeline(transaction=False) as pipe:
            pipe.ttl(f"login_pause:{ip}:{key}")
            pipe.ttl(f"login_pause:{key}")
            left: list[int] = await pipe.execute()
        return max(0, *left)  # -2: no pause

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
