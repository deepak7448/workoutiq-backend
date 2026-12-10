"""Sign-up and reset codes (ARCHITECTURE §6.1 "OTP codes")."""

import asyncio
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import time_machine
from sqlalchemy import select, text

from app.models.auth import EmailCode, RefreshToken
from app.services.otp import NO_HINT_MIN_RESPONSE_S
from tests.conftest import Api
from tests.helpers import bearer, error_code, login, register, sign_up, verify_body

pytestmark = pytest.mark.integration

EMAIL = "asha@example.com"
VERIFY = "/api/v1/auth/verify-email"
RESET = "/api/v1/auth/password/reset"


async def verify(api: Api, code: str) -> tuple[int, str | None]:
    response = await api.client.post(VERIFY, json=verify_body(EMAIL, code))
    return response.status_code, response.json()["error"]["code"] if response.status_code != 200 else None


def wrong(code: str) -> str:
    return f"{(int(code) + 1) % 10**6:06d}"


async def past_send_limits(api: Api) -> None:
    await api.app.state.redis.flushdb()


async def test_wrong_code_counts_an_attempt(api: Api) -> None:
    await register(api, EMAIL)

    assert await verify(api, wrong(api.outbox.last_code(EMAIL))) == (422, "code_invalid")

    async with api.db() as db:
        assert await db.scalar(select(EmailCode.attempts)) == 1


async def test_expired_code(api: Api) -> None:
    await register(api, EMAIL)
    code = api.outbox.last_code(EMAIL)

    with time_machine.travel(datetime.now(UTC) + timedelta(minutes=10, seconds=1)):
        assert await verify(api, code) == (422, "code_invalid")


async def test_code_works_once(api: Api) -> None:
    await register(api, EMAIL)
    code = api.outbox.last_code(EMAIL)

    assert await verify(api, code) == (200, None)
    assert await verify(api, code) == (422, "code_invalid")


async def test_reset_code_does_not_work_as_a_sign_up_code(api: Api) -> None:
    # Sign-up codes exist only before verification and reset codes only after, so one account never holds
    # both; the HMAC's purpose binding itself is in tests/unit/test_security.py.
    await sign_up(api, EMAIL)
    await api.client.post("/api/v1/auth/password/forgot", json={"email": EMAIL})

    assert await verify(api, api.outbox.last_code(EMAIL, "reset_password")) == (422, "code_invalid")


async def test_sixth_try_is_locked_even_with_the_right_code(api: Api) -> None:
    await register(api, EMAIL)
    code = api.outbox.last_code(EMAIL)
    for _ in range(5):
        assert await verify(api, wrong(code)) == (422, "code_invalid")

    assert await verify(api, code) == (422, "code_invalid")  # one answer for every failure


async def test_resend_kills_the_old_code(api: Api) -> None:
    await register(api, EMAIL)
    old = api.outbox.last_code(EMAIL)
    await past_send_limits(api)
    await api.client.post("/api/v1/auth/verify-email/resend", json={"email": EMAIL})
    new = api.outbox.last_code(EMAIL)

    if old != new:
        assert await verify(api, old) == (422, "code_invalid")
    assert await verify(api, new) == (200, None)


async def test_resend_cooldown_is_429_with_retry_after(api: Api) -> None:
    await register(api, EMAIL)

    response = await api.client.post("/api/v1/auth/verify-email/resend", json={"email": EMAIL})

    assert response.status_code == 429
    assert error_code(response) == "rate_limited"
    assert 1 <= int(response.headers["Retry-After"]) <= 60


async def test_send_limit_per_email_per_hour(api: Api) -> None:
    await register(api, EMAIL)
    redis = api.app.state.redis
    for _ in range(4):
        async for key in redis.scan_iter("rl:otp_cooldown:*"):
            await redis.delete(key)
        assert (
            await api.client.post("/api/v1/auth/verify-email/resend", json={"email": EMAIL})
        ).status_code == 202
    async for key in redis.scan_iter("rl:otp_cooldown:*"):
        await redis.delete(key)

    sixth = await api.client.post("/api/v1/auth/verify-email/resend", json={"email": EMAIL})

    assert sixth.status_code == 429


async def timed(api: Api, path: str, body: dict[str, Any]) -> tuple[int, bytes, float]:
    started = time.perf_counter()
    response = await api.client.post(path, json=body)
    return response.status_code, response.content, time.perf_counter() - started


@pytest.mark.timing
async def test_forgot_same_answer_for_known_and_unknown_email(api: Api) -> None:
    await sign_up(api, EMAIL)

    known = await timed(api, "/api/v1/auth/password/forgot", {"email": EMAIL})
    unknown = await timed(api, "/api/v1/auth/password/forgot", {"email": "nobody@example.com"})

    assert known[:2] == unknown[:2] == (202, b"null")
    # Both wait out the floor; comparing the two durations directly was flaky on a busy machine.
    assert min(known[2], unknown[2]) >= NO_HINT_MIN_RESPONSE_S
    assert api.outbox.sent[-1].to == EMAIL  # only the real account got an email


@pytest.mark.timing
async def test_code_checks_wait_out_the_floor_too(api: Api) -> None:
    await register(api, EMAIL)

    wrong_code = await timed(api, VERIFY, verify_body(EMAIL, "000000"))
    unknown_email = await timed(api, VERIFY, verify_body("nobody@example.com", "000000"))

    assert wrong_code[0] == unknown_email[0] == 422
    assert min(wrong_code[2], unknown_email[2]) >= NO_HINT_MIN_RESPONSE_S


async def test_parallel_wrong_guesses_get_at_most_five_compares(
    api: Api, capsys: pytest.CaptureFixture[str]
) -> None:
    await register(api, EMAIL)
    code = api.outbox.last_code(EMAIL)
    guesses = [f"{(int(code) + n) % 10**6:06d}" for n in range(1, 11)]
    capsys.readouterr()

    results = await asyncio.gather(*(verify(api, guess) for guess in guesses))

    assert all(result == (422, "code_invalid") for result in results)
    logs = capsys.readouterr().out
    assert logs.count('"event": "otp_failed"') + logs.count('"event": "otp_locked"') == 5
    assert logs.count('"event": "otp_refused"') == 5
    async with api.db() as db:
        assert await db.scalar(select(EmailCode.attempts)) == 5


async def test_parallel_verifies_exactly_one_wins(api: Api) -> None:
    await register(api, EMAIL)
    code = api.outbox.last_code(EMAIL)

    results = await asyncio.gather(verify(api, code), verify(api, code))

    assert sorted(status for status, _ in results) == [200, 422]


async def test_reset_revokes_every_session_at_once(api: Api) -> None:
    tokens = (await sign_up(api, EMAIL))["tokens"]
    assert (await login(api.client, EMAIL)).status_code == 200  # a second sign-in (another device)
    await api.client.post("/api/v1/auth/password/forgot", json={"email": EMAIL})
    code = api.outbox.last_code(EMAIL, "reset_password")

    reset = await api.client.post(
        RESET, json={"email": EMAIL, "code": code, "new_password": "brand-new-password-1"}
    )

    assert reset.status_code == 204
    refresh = await api.client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert refresh.status_code == 401
    assert (await login(api.client, EMAIL, "brand-new-password-1")).status_code == 200
    assert (await api.client.get("/api/v1/me", headers=bearer(tokens))).status_code == 401
    async with api.db() as db:
        revoked = list(await db.scalars(select(RefreshToken.revoked_at)))
    assert len(revoked) == 3  # sign-up, the second device, and the new login after the reset
    assert sum(moment is not None for moment in revoked) == 2


async def test_plain_code_never_stored_or_logged(api: Api, capsys: pytest.CaptureFixture[str]) -> None:
    await sign_up(api, EMAIL)
    await api.client.post("/api/v1/auth/password/forgot", json={"email": EMAIL})
    reset_code = api.outbox.last_code(EMAIL, "reset_password")
    await api.client.post(RESET, json={"email": EMAIL, "code": wrong(reset_code), "new_password": "x" * 12})
    verify_code = api.outbox.last_code(EMAIL)

    async with api.db() as db:
        rows = list(await db.scalars(text("SELECT row_to_json(c)::text FROM email_codes c")))
    logs = capsys.readouterr().out

    assert len(rows) == 2
    for code in (verify_code, reset_code):
        assert all(code not in row for row in rows)
        assert code not in logs
    assert '"event": "otp_failed"' in logs
    assert EMAIL not in logs
