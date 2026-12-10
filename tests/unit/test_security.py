import uuid
from datetime import timedelta

import pytest
from argon2 import PasswordHasher

from app.core.config import JwtKey
from app.core.security import (
    TokenError,
    decode_token,
    encode_token,
    hash_password,
    new_otp_code,
    otp_hmac,
    password_needs_rehash,
    verify_password,
)

pytestmark = pytest.mark.unit

OLD = JwtKey(kid="k0", secret="old-test-secret-that-is-long-enough-0123")
NEW = JwtKey(kid="k1", secret="new-test-secret-that-is-long-enough-4567")
USER = uuid.uuid4()
FAMILY = uuid.uuid4()


ISSUER = "workoutiq-test"


def token(
    key: JwtKey = NEW, ttl: timedelta = timedelta(minutes=15), kind: str = "access", issuer: str = ISSUER
) -> str:
    value, _ = encode_token(key, kind, issuer=issuer, sub=USER, family_id=FAMILY, ttl=ttl)  # type: ignore[arg-type]
    return value


def decode(keys: list[JwtKey], value: str, kind: str = "access", **options: bool) -> dict[str, object]:
    return decode_token(keys, value, kind, issuer=ISSUER, **options)  # type: ignore[arg-type]


async def test_password_hash_verifies_and_rejects() -> None:
    stored = await hash_password("correct-horse-battery")

    assert stored.startswith("$argon2id$")
    assert await verify_password(stored, "correct-horse-battery")
    assert not await verify_password(stored, "wrong")
    assert not await verify_password("not-a-hash", "anything")
    assert not password_needs_rehash(stored)


def test_weaker_old_hash_needs_rehash() -> None:
    old = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash("pw")

    assert password_needs_rehash(old)


def test_token_round_trip() -> None:
    claims = decode([NEW], token())

    assert claims["sub"] == str(USER)
    assert claims["fam"] == str(FAMILY)


def test_expired_token() -> None:
    with pytest.raises(TokenError) as error:
        decode([NEW], token(ttl=timedelta(seconds=-1)))
    assert error.value.reason == "expired"


@pytest.mark.parametrize(
    ("keys", "kind"),
    [
        ([OLD], "access"),  # unknown kid
        ([JwtKey(kid="k1", secret="a-different-secret-with-the-same-kid-00")], "access"),  # bad signature
        ([NEW], "refresh"),  # an access token used as a refresh token
    ],
)
def test_invalid_tokens(keys: list[JwtKey], kind: str) -> None:
    with pytest.raises(TokenError) as error:
        decode(keys, token(), kind)
    assert error.value.reason == "invalid"


def test_expired_token_can_be_read_for_logout_only() -> None:
    expired = token(ttl=timedelta(seconds=-1))

    assert decode([NEW], expired, verify_exp=False)["fam"] == str(FAMILY)


def test_token_from_another_environment_is_refused() -> None:
    with pytest.raises(TokenError):
        decode([NEW], token(issuer="workoutiq-prod"))


def test_key_rotation_old_tokens_verify_until_the_key_is_dropped() -> None:
    issued_with_old_key = token(OLD)

    assert decode([NEW, OLD], issued_with_old_key)["sub"] == str(USER)
    with pytest.raises(TokenError):
        decode([NEW], issued_with_old_key)


def test_otp_code_is_six_digits() -> None:
    codes = {new_otp_code() for _ in range(200)}

    assert all(len(code) == 6 and code.isdigit() for code in codes)
    assert len(codes) > 150  # not a constant


def test_otp_hmac_depends_on_pepper_purpose_and_subject() -> None:
    base = otp_hmac("pepper", "verify_email", "user-1", "123456")

    assert base == otp_hmac("pepper", "verify_email", "user-1", "123456")
    assert base != otp_hmac("pepper", "reset_password", "user-1", "123456")
    assert base != otp_hmac("pepper", "verify_email", "user-2", "123456")
    assert base != otp_hmac("other", "verify_email", "user-1", "123456")
    assert b"123456" not in base
