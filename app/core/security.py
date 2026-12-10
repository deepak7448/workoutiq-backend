"""Passwords (Argon2id), JWTs (HS256 with key ids) and the hashes we store instead of secrets."""

import asyncio
import hashlib
import hmac
import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from argon2.profiles import RFC_9106_LOW_MEMORY

from app.core.config import JwtKey

TokenType = Literal["access", "refresh"]
TOKEN_AUDIENCE = "workoutiq-api"  # noqa: S105 (a name, not a secret)

# RFC 9106 low-memory profile: time cost 3, 64 MiB, parallelism 4 (ARCHITECTURE §6.1).
password_hasher = PasswordHasher.from_parameters(RFC_9106_LOW_MEMORY)
# Login verifies against this when the email is unknown, so both cases take about the same time.
DUMMY_PASSWORD_HASH = password_hasher.hash("not-a-real-password")
# Argon2 runs on its own threads so it never blocks the event loop, and never queues behind other to_thread
# work. Each run takes 64 MiB, so one thread per CPU caps both CPU and memory.
ARGON2_POOL = ThreadPoolExecutor(max_workers=os.cpu_count() or 1, thread_name_prefix="argon2")


def _verify(password_hash: str, password: str) -> bool:
    try:
        return password_hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


async def hash_password(password: str) -> str:
    return await asyncio.get_running_loop().run_in_executor(ARGON2_POOL, password_hasher.hash, password)


async def verify_password(password_hash: str, password: str) -> bool:
    return await asyncio.get_running_loop().run_in_executor(ARGON2_POOL, _verify, password_hash, password)


def password_needs_rehash(password_hash: str) -> bool:
    return password_hasher.check_needs_rehash(password_hash)


class TokenError(Exception):
    def __init__(self, reason: Literal["expired", "invalid"]) -> None:
        super().__init__(reason)
        self.reason = reason


def encode_token(
    key: JwtKey,
    token_type: TokenType,
    *,
    issuer: str,
    sub: UUID,
    family_id: UUID,
    ttl: timedelta,
    extra: dict[str, Any] | None = None,
    jti: str | None = None,
) -> tuple[str, str]:
    """Returns (token, jti). A random jti unless one is given."""
    now = datetime.now(UTC)
    jti = jti or uuid4().hex
    claims = {
        "iss": issuer,
        "aud": TOKEN_AUDIENCE,
        "typ": token_type,
        "sub": str(sub),
        "fam": str(family_id),
        "jti": jti,
        "iat": now,
        "exp": now + ttl,
        **(extra or {}),
    }
    return jwt.encode(claims, key.secret, algorithm="HS256", headers={"kid": key.kid}), jti


def decode_token(
    keys: list[JwtKey], token: str, token_type: TokenType, *, issuer: str, verify_exp: bool = True
) -> dict[str, Any]:
    """Checks the signature (by `kid`), issuer, audience, type and, unless told not to, expiry.
    Raises TokenError."""
    try:
        kid = jwt.get_unverified_header(token).get("kid")
        key = next((key for key in keys if key.kid == kid), None)
        if key is None:
            raise TokenError("invalid")
        claims: dict[str, Any] = jwt.decode(
            token,
            key.secret,
            algorithms=["HS256"],
            issuer=issuer,
            audience=TOKEN_AUDIENCE,
            options={
                "require": ["exp", "iat", "sub", "jti", "fam", "typ", "iss", "aud"],
                "verify_exp": verify_exp,
            },
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenError("expired") from exc
    except jwt.InvalidTokenError as exc:
        raise TokenError("invalid") from exc
    if claims["typ"] != token_type:
        raise TokenError("invalid")
    return claims


def sha256(value: str) -> bytes:
    """For random tokens (refresh `jti`): long enough that a plain hash can't be reversed."""
    return hashlib.sha256(value.encode()).digest()


def next_refresh_jti(key: JwtKey, jti: str) -> str:
    """The jti of the refresh token that replaces `jti`. Derived, not random, so two refreshes sent at once
    with the same token get the same next token, and the one row per user can hold it (ARCHITECTURE §6.2)."""
    return hmac.new(key.secret.encode(), f"refresh-rotation:{jti}".encode(), hashlib.sha256).hexdigest()[:32]


def new_otp_code() -> str:
    # CSPRNG, never `random`.
    return f"{secrets.randbelow(10**6):06d}"


def otp_hmac(pepper: str, purpose: str, subject: str, code: str) -> bytes:
    """A 6-digit code has only a million values, so a plain hash could be brute-forced from a database leak;
    the server-side pepper prevents that. Purpose and subject in the message bind the code to both."""
    return hmac.new(pepper.encode(), f"{purpose}:{subject}:{code}".encode(), hashlib.sha256).digest()


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def same_secret(a: str, b: str) -> bool:
    """Constant-time comparison for values an attacker may probe (CSRF tokens)."""
    return hmac.compare_digest(a.encode(), b.encode())
