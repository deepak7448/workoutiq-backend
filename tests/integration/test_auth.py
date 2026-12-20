"""Sign-up, sign-in, refresh rotation, sign-out, suspension and rate limits (BUILD_PLAN phase 1)."""

import asyncio
import time
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
import time_machine
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import func, select, update

from app.models.auth import Profile, RefreshToken, User, UserConsent
from tests.conftest import Api
from tests.helpers import (
    PASSWORD,
    bearer,
    error_code,
    login,
    register,
    register_body,
    sign_up,
    verify_body,
    verify_email,
)
from tests.integration.test_account_deletion import shorten_pauses

pytestmark = pytest.mark.integration

EMAIL = "asha@example.com"
ATTACKER_PASSWORD = "attackers-own-password"
ATTACKER_DETAILS = {"password": ATTACKER_PASSWORD, "full_name": "Mallory", "date_of_birth": "1990-01-01"}


async def test_register_verify_gives_tokens_and_me(api: Api) -> None:
    response = await register(api, EMAIL)
    assert response.status_code == 202
    assert response.json() == {"verification": "sent"}

    body = await verify_email(api, EMAIL)

    assert body["tokens"]["token_type"] == "Bearer"
    assert body["tokens"]["access_expires_in"] == 900
    assert body["user"]["email"] == EMAIL
    assert body["user"]["email_verified"] is True
    assert body["user"]["role"] == "user"
    assert body["user"]["plan"] == "free"
    assert body["user"]["profile"]["full_name"] == "Asha"
    assert body["user"]["settings"] == {
        "theme": "dark",
        "language": "en",
        "hr_to_account": False,
        "activity_to_account": False,
        "water_target_glasses": None,
        "saved_muscles": [],
        "meal_plans": {},
        "saved_programs": [],
        "program_days": {},
    }
    me = await api.client.get("/api/v1/me", headers=bearer(body["tokens"]))
    assert me.status_code == 200
    assert me.json() == body["user"]


async def test_register_records_consents(api: Api) -> None:
    await sign_up(api, EMAIL)

    async with api.db() as db:
        kinds = set(await db.scalars(select(UserConsent.kind)))
    assert kinds == {"terms", "privacy_notice"}


async def test_register_existing_email_same_answer_and_notice_email(api: Api) -> None:
    await sign_up(api, EMAIL)
    await api.app.state.redis.flushdb()  # past the resend cool-down

    again = await register(api, EMAIL)

    assert again.status_code == 202
    assert again.json() == {"verification": "sent"}
    assert api.outbox.sent[-1].template == "account_exists"


# Takeover attempts (ARCHITECTURE §6.1, D-21): the attacker signs up with the owner's email and a password
# they know (P_A). The account's password is only ever the one typed on the code screen, by whoever holds
# the inbox, so each attempt ends with the owner's password.


async def register_as_attacker(api: Api) -> None:
    await clear_send_cooldown(api)
    body = register_body(EMAIL, **ATTACKER_DETAILS)
    assert (await api.client.post("/api/v1/auth/register", json=body)).status_code == 202


async def clear_send_cooldown(api: Api) -> None:
    await api.app.state.redis.flushdb()


async def assert_owner_has_the_account(api: Api) -> None:
    assert (await login(api.client, EMAIL)).status_code == 200
    assert (await login(api.client, EMAIL, ATTACKER_PASSWORD)).status_code == 401


async def test_register_stores_only_the_email(api: Api) -> None:
    await register(api, EMAIL)

    async with api.db() as db:
        assert await db.scalar(select(User.password_hash).where(User.email == EMAIL)) is None
        assert await db.scalar(select(func.count()).select_from(Profile)) == 0
        assert await db.scalar(select(func.count()).select_from(UserConsent)) == 0


async def test_squat_before_the_owner_signs_up(api: Api) -> None:
    """Nothing the squatter sent stays: password, name, birth date and consents all come from the verify."""
    await register_as_attacker(api)
    await clear_send_cooldown(api)
    await register(api, EMAIL)
    verified_from = datetime.now(UTC)

    signed_in = await verify_email(api, EMAIL)

    await assert_owner_has_the_account(api)
    assert signed_in["user"]["profile"]["full_name"] == "Asha"
    async with api.db() as db:
        profile = await db.scalar(select(Profile))
        consented_at = list(await db.scalars(select(UserConsent.accepted_at)))
    assert profile is not None
    assert profile.date_of_birth is None  # the owner gave none; the squatter's isn't kept
    assert len(consented_at) == 2
    assert all(moment >= verified_from for moment in consented_at)


async def test_finished_sign_up_refuses_a_leftover_verify_code(api: Api) -> None:
    await register(api, EMAIL)
    leftover = api.outbox.last_code(EMAIL)
    async with api.db() as db:  # verified some other way meanwhile (e.g. a code from a second register)
        await db.execute(update(User).values(email_verified_at=datetime.now(UTC), password_hash="x"))
        await db.commit()

    response = await api.client.post("/api/v1/auth/verify-email", json=verify_body(EMAIL, leftover))

    assert response.status_code == 422
    assert error_code(response) == "code_invalid"


async def test_unfinished_sign_up_has_no_password_to_reset(api: Api) -> None:
    await register(api, EMAIL)
    await clear_send_cooldown(api)

    forgot = await api.client.post("/api/v1/auth/password/forgot", json={"email": EMAIL})
    reset = await api.client.post(
        "/api/v1/auth/password/reset",
        json={"email": EMAIL, "code": api.outbox.last_code(EMAIL), "new_password": ATTACKER_PASSWORD},
    )

    assert forgot.status_code == 202
    assert [message.template for message in api.outbox.sent] == ["verify_email"]  # no reset code sent
    assert reset.status_code == 422  # not even the sign-up code works here
    await verify_email(api, EMAIL)  # the sign-up still finishes normally


async def test_sign_up_again_over_the_owners_unverified_one(api: Api) -> None:
    await register(api, EMAIL)
    await register_as_attacker(api)

    await verify_email(api, EMAIL)  # the newest code in the owner's inbox

    await assert_owner_has_the_account(api)


async def test_burn_the_owners_code_then_sign_up_again(api: Api) -> None:
    await register(api, EMAIL)
    code = api.outbox.last_code(EMAIL)
    for _ in range(5):
        body = verify_body(EMAIL, f"{(int(code) + 1) % 10**6:06d}", **ATTACKER_DETAILS)
        await api.client.post("/api/v1/auth/verify-email", json=body)
    await register_as_attacker(api)

    await verify_email(api, EMAIL)

    await assert_owner_has_the_account(api)


async def test_owner_finishes_sign_up_after_the_attackers_sign_up(api: Api) -> None:
    """The owner's code expires; the attacker signs up; the owner tries to sign in (401, nothing sent), then
    asks for a new code and enters it."""
    await register(api, EMAIL)
    with time_machine.travel(datetime.now(UTC) + timedelta(minutes=11)):
        await register_as_attacker(api)
        assert (await login(api.client, EMAIL)).status_code == 401
        await clear_send_cooldown(api)
        resend = await api.client.post("/api/v1/auth/verify-email/resend", json={"email": EMAIL})
        assert resend.status_code == 202
        await verify_email(api, EMAIL)

    await assert_owner_has_the_account(api)


async def test_verify_checks_the_sign_up_rules(api: Api) -> None:
    await register(api, EMAIL)
    body = verify_body(EMAIL, api.outbox.last_code(EMAIL), password="password123")

    response = await api.client.post("/api/v1/auth/verify-email", json=body)

    assert response.status_code == 422
    assert response.json()["error"]["fields"] == {"password": {"key": "errors.password_common", "params": {}}}


@pytest.mark.parametrize(
    ("changes", "field", "key"),
    [
        ({"password": "short"}, "password", "errors.password_too_short"),
        ({"password": "password123"}, "password", "errors.password_common"),
        ({"adult_confirmed": False}, "adult_confirmed", "errors.age_under_18"),
        (
            {"date_of_birth": date.today().replace(year=date.today().year - 17).isoformat()},
            "date_of_birth",
            "errors.age_under_18",
        ),
        ({"email": "not-an-email"}, "email", "errors.email_invalid"),
    ],
)
async def test_register_validation(api: Api, changes: dict[str, object], field: str, key: str) -> None:
    response = await api.client.post("/api/v1/auth/register", json=register_body(EMAIL) | changes)

    assert response.status_code == 422
    assert error_code(response) == "validation_failed"
    assert response.json()["error"]["fields"][field]["key"] == key


async def test_login_wrong_password_looks_like_unknown_email(api: Api) -> None:
    await sign_up(api, EMAIL)

    started = time.perf_counter()
    wrong_password = await login(api.client, EMAIL, "wrong-password-here")
    wrong_password_s = time.perf_counter() - started
    started = time.perf_counter()
    unknown_email = await login(api.client, "nobody@example.com")
    unknown_email_s = time.perf_counter() - started

    assert wrong_password.status_code == unknown_email.status_code == 401
    body_a, body_b = wrong_password.json()["error"], unknown_email.json()["error"]
    assert {**body_a, "request_id": None} == {**body_b, "request_id": None}
    assert body_a["code"] == "invalid_credentials"
    # Both run Argon2 once; allow generous noise on a busy test machine.
    assert abs(wrong_password_s - unknown_email_s) < 0.25


async def test_login_signs_in(api: Api) -> None:
    await sign_up(api, EMAIL)

    response = await login(api.client, EMAIL)

    assert response.status_code == 200
    assert response.json()["user"]["email"] == EMAIL


async def test_unfinished_sign_up_cannot_sign_in_and_gets_no_code(api: Api) -> None:
    await sign_up(api, "someone@example.com")
    wrong_password = await login(api.client, "someone@example.com", "wrong-password-here")
    await register(api, EMAIL)
    await clear_send_cooldown(api)
    sent_before = len(api.outbox.sent)

    unverified = await login(api.client, EMAIL)

    assert unverified.status_code == wrong_password.status_code == 401
    assert without_request_id(unverified) == without_request_id(wrong_password)
    assert len(api.outbox.sent) == sent_before


def without_request_id(response: Response) -> dict[str, object]:
    error: dict[str, object] = response.json()["error"]
    return {key: value for key, value in error.items() if key != "request_id"}


async def suspend(api: Api, email: str) -> None:
    async with api.db() as db:
        await db.execute(update(User).where(User.email == email).values(status="suspended"))
        await db.commit()


async def test_suspended_403_on_login_and_with_old_token(api: Api) -> None:
    body = await sign_up(api, EMAIL)
    await suspend(api, EMAIL)

    assert error_code(await login(api.client, EMAIL)) == "account_suspended"
    me = await api.client.get("/api/v1/me", headers=bearer(body["tokens"]))
    assert me.status_code == 403
    assert error_code(me) == "account_suspended"


async def refresh(api: Api, tokens: dict[str, Any]) -> Response:
    return await api.client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})


async def revoked_rows(api: Api) -> int:
    async with api.db() as db:
        query = select(func.count()).select_from(RefreshToken).where(RefreshToken.revoked_at.is_not(None))
        return int(await db.scalar(query) or 0)


async def test_refresh_rotates_and_reuse_after_the_grace_window_revokes_family(api: Api) -> None:
    first = (await sign_up(api, EMAIL))["tokens"]

    rotated = await refresh(api, first)
    assert rotated.status_code == 200
    second = rotated.json()
    assert second["refresh_token"] != first["refresh_token"]

    with time_machine.travel(datetime.now(UTC) + timedelta(seconds=16)):  # past the 15 s grace window
        reused = await refresh(api, first)
        assert reused.status_code == 401
        assert error_code(reused) == "token_reused"
        # The theft signal ends the whole sign-in, including the newest token.
        assert (await refresh(api, second)).status_code == 401
    async with api.db() as db:
        live = await db.scalar(select(RefreshToken.id).where(RefreshToken.revoked_at.is_(None)))
    assert live is None


async def test_parallel_refreshes_with_one_token_both_succeed(api: Api) -> None:
    tokens = (await sign_up(api, EMAIL))["tokens"]

    results = await asyncio.gather(refresh(api, tokens), refresh(api, tokens))

    assert [result.status_code for result in results] == [200, 200]
    for result in results:  # each pair works and the family wasn't revoked
        assert (await refresh(api, result.json())).status_code == 200
    assert await revoked_rows(api) == 0


async def test_grace_window_never_reopens_a_signed_out_session(api: Api) -> None:
    tokens = (await sign_up(api, EMAIL))["tokens"]
    assert (await refresh(api, tokens)).status_code == 200
    assert (await api.client.post("/api/v1/auth/logout", headers=bearer(tokens))).status_code == 204

    response = await refresh(api, tokens)  # within 15 s of its use, but the family is revoked

    assert response.status_code == 401


async def test_refresh_with_access_token_is_refused(api: Api) -> None:
    tokens = (await sign_up(api, EMAIL))["tokens"]

    response = await api.client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["access_token"]})

    assert response.status_code == 401
    assert error_code(response) == "unauthenticated"


async def test_logout_ends_the_session_at_once(api: Api) -> None:
    tokens = (await sign_up(api, EMAIL))["tokens"]

    out = await api.client.post("/api/v1/auth/logout", headers=bearer(tokens))
    assert out.status_code == 204

    response = await api.client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert response.status_code == 401
    old_access = await api.client.get("/api/v1/me", headers=bearer(tokens))
    assert old_access.status_code == 401


async def test_logout_works_with_an_expired_access_token(api: Api) -> None:
    tokens = (await sign_up(api, EMAIL))["tokens"]

    with time_machine.travel(datetime.now(UTC) + timedelta(minutes=16)):
        out = await api.client.post("/api/v1/auth/logout", headers=bearer(tokens))

    assert out.status_code == 204
    response = await api.client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert response.status_code == 401


async def test_logout_with_a_forged_token_is_401(api: Api) -> None:
    response = await api.client.post("/api/v1/auth/logout", headers={"Authorization": "Bearer not.a.jwt"})

    assert response.status_code == 401


async def test_change_password_gives_this_device_a_new_session(api: Api) -> None:
    old = (await sign_up(api, EMAIL))["tokens"]

    response = await api.client.post(
        "/api/v1/auth/password/change",
        headers=bearer(old),
        json={"current_password": PASSWORD, "new_password": "brand-new-password-1"},
    )

    assert response.status_code == 200
    new = response.json()
    # A stolen copy of the old tokens stops working; this device goes on with the new pair.
    assert (await api.client.get("/api/v1/me", headers=bearer(old))).status_code == 401
    assert (await refresh(api, old)).status_code == 401
    assert (await api.client.get("/api/v1/me", headers=bearer(new))).status_code == 200
    assert (await refresh(api, new)).status_code == 200
    assert api.outbox.sent[-1].template == "verify_email"  # no "new sign-in" email for this
    assert (await login(api.client, EMAIL, "brand-new-password-1")).status_code == 200


async def test_change_password_wrong_current(api: Api) -> None:
    tokens = (await sign_up(api, EMAIL))["tokens"]

    response = await api.client.post(
        "/api/v1/auth/password/change",
        headers=bearer(tokens),
        json={"current_password": "not-my-password", "new_password": "brand-new-password-1"},
    )

    assert response.status_code == 422
    assert response.json()["error"]["fields"]["current_password"]["key"] == "errors.password_wrong"


async def test_login_rate_limit_429_with_retry_after(api: Api) -> None:
    for _ in range(5):
        assert (await login(api.client, EMAIL, "wrong-password-here")).status_code == 401

    response = await login(api.client, EMAIL, "wrong-password-here")

    assert response.status_code == 429
    assert error_code(response) == "rate_limited"
    assert 1 <= int(response.headers["Retry-After"]) <= 60


async def test_ten_failures_from_one_address_pause_that_address(api: Api) -> None:
    await sign_up(api, EMAIL)
    for _ in range(10):
        await clear_login_rate_limits(api)  # so the per-minute limit doesn't answer first
        await login(api.client, EMAIL, "wrong-password-here")
    await clear_login_rate_limits(api)

    paused = await login(api.client, EMAIL)  # the right password, during the pause
    elsewhere = await login(client_from(api, "10.0.0.9"), EMAIL)

    assert paused.status_code == 401
    assert error_code(paused) == "invalid_credentials"
    assert elsewhere.status_code == 200  # the person can still sign in from their own network


async def test_fifty_failures_across_addresses_pause_the_email(api: Api) -> None:
    await sign_up(api, EMAIL)
    for network in range(6):  # 9 failures each: under the per-address pause, 54 in all
        client = client_from(api, f"10.0.1.{network}")
        for _ in range(9):
            await clear_login_rate_limits(api)
            await login(client, EMAIL, "wrong-password-here")
    await clear_login_rate_limits(api)

    response = await login(client_from(api, "10.0.2.1"), EMAIL)

    assert response.status_code == 401
    assert error_code(response) == "invalid_credentials"


async def test_wrong_current_password_counts_toward_the_sign_in_pause(api: Api) -> None:
    tokens = (await sign_up(api, EMAIL))["tokens"]
    for _ in range(5):
        await api.client.post(
            "/api/v1/auth/password/change",
            headers=bearer(tokens),
            json={"current_password": "not-my-password", "new_password": "brand-new-password-1"},
        )
    await api.app.state.redis.delete(
        *[key async for key in api.app.state.redis.scan_iter("rlw:password_change:*")]
    )
    for _ in range(5):
        await login(api.client, EMAIL, "wrong-password-here")
    await clear_login_rate_limits(api)

    assert (await login(api.client, EMAIL)).status_code == 401


async def test_a_password_change_while_sign_in_is_paused_is_429_and_doesnt_extend_it(api: Api) -> None:
    """User decision 2026-12-12: the signed-in person is told to wait; the password isn't checked or
    changed."""
    tokens = (await sign_up(api, EMAIL))["tokens"]
    for _ in range(10):
        await clear_login_rate_limits(api)
        await login(api.client, EMAIL, "wrong-password-here")
    pauses = await shorten_pauses(api, 100)

    response = await api.client.post(
        "/api/v1/auth/password/change",
        headers=bearer(tokens),
        json={"current_password": PASSWORD, "new_password": "brand-new-password-1"},
    )

    assert response.status_code == 429
    assert error_code(response) == "rate_limited"
    assert 0 < response.json()["error"]["params"]["retry_after_s"] <= 100
    assert [await api.app.state.redis.ttl(key) for key in pauses] <= [100] * len(pauses)
    await api.app.state.redis.delete(*pauses)
    await clear_login_rate_limits(api)
    assert (await login(api.client, EMAIL)).status_code == 200  # the old password still works


async def test_missing_or_bad_token_is_401(api: Api) -> None:
    missing = await api.client.get("/api/v1/me")
    bad = await api.client.get("/api/v1/me", headers={"Authorization": "Bearer nonsense"})

    assert missing.status_code == bad.status_code == 401
    assert error_code(missing) == error_code(bad) == "unauthenticated"


def client_from(api: Api, ip: str) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=api.app, client=(ip, 50000)), base_url="http://testserver")


async def clear_login_rate_limits(api: Api) -> None:
    redis = api.app.state.redis
    async for key in redis.scan_iter("rlw:login:*"):
        await redis.delete(key)


async def test_body_over_one_megabyte_is_413(api: Api) -> None:
    response = await api.client.post("/api/v1/auth/login", json={"email": EMAIL, "password": "x" * 1_100_000})

    assert response.status_code == 413
    assert error_code(response) == "payload_too_large"
