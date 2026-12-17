"""Every error answers with the one body (API.md §2, ARCHITECTURE §12) and the status the apps map:
phone 401 → signed out, 403 `account_suspended` → signed out, 413 / 422 → invalid, 429 / 5xx → retry
(API.md §4.6); admin `fields` = `{path: {key, params}}` (workoutiq-admin src/shared/lib/api/errors.ts)."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import time_machine
from httpx import Response

from app.seed.load import load_catalogue
from app.seed.read import read_seed
from tests.conftest import Api
from tests.helpers import (
    PASSWORD,
    bearer,
    login,
    plan_limits_on,
    register,
    register_body,
    sign_up,
    verify_body,
)
from tests.integration.test_auth import suspend
from tests.integration.test_auth_admin import admin_login, cookie_header, make_staff

pytestmark = pytest.mark.contract

EMAIL = "asha@example.com"
ERROR_KEYS = {"code", "message_key", "params", "fields", "details", "request_id"}


def assert_error(response: Response, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    error: dict[str, Any] = response.json()["error"]
    assert set(error) == ERROR_KEYS
    assert error["code"] == code
    assert error["message_key"] == f"errors.{code}"
    assert error["request_id"] == response.headers["x-request-id"]
    for field in error["fields"].values():
        assert set(field) == {"key", "params"}
        assert field["key"].startswith("errors.")
    return error


async def verify(api: Api, email: str, code: str) -> Response:
    return await api.client.post("/api/v1/auth/verify-email", json=verify_body(email, code))


def wrong_code(code: str) -> str:
    return f"{(int(code) + 1) % 1_000_000:06d}"


# One way to get each code over HTTP. Not reachable in Phase 1: `forbidden` (no admin routes yet),
# `conflict` (staff creation is CLI only), `server_error` (tests/unit/test_errors.py covers its body).


async def bad_request(api: Api) -> Response:
    return await api.client.post(
        "/api/v1/auth/login", content=b"{", headers={"Content-Type": "application/json"}
    )


async def unauthenticated(api: Api) -> Response:
    return await api.client.get("/api/v1/me")


async def token_expired(api: Api) -> Response:
    tokens = (await sign_up(api, EMAIL))["tokens"]
    with time_machine.travel(datetime.now(UTC) + timedelta(seconds=tokens["access_expires_in"] + 1)):
        return await api.client.get("/api/v1/me", headers=bearer(tokens))


async def token_reused(api: Api) -> Response:
    old = {"refresh_token": (await sign_up(api, EMAIL))["tokens"]["refresh_token"]}
    await api.client.post("/api/v1/auth/refresh", json=old)
    with time_machine.travel(datetime.now(UTC) + timedelta(seconds=16)):  # past the 15 s grace (ARCH §6.2)
        return await api.client.post("/api/v1/auth/refresh", json=old)


async def invalid_credentials(api: Api) -> Response:
    return await login(api.client, "nobody@example.com")


async def unfinished_sign_up(api: Api) -> Response:
    await register(api, EMAIL)
    return await login(api.client, EMAIL)


async def account_suspended(api: Api) -> Response:
    tokens = (await sign_up(api, EMAIL))["tokens"]
    await suspend(api, EMAIL)
    return await api.client.get("/api/v1/me", headers=bearer(tokens))


async def suspended_refresh(api: Api) -> Response:
    # The phone refreshes before it retries; this must also say "suspended", not "signed out".
    tokens = (await sign_up(api, EMAIL))["tokens"]
    await suspend(api, EMAIL)
    return await api.client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})


async def csrf_failed(api: Api) -> Response:
    await make_staff(api)
    return await api.client.post("/api/v1/auth/logout", headers=cookie_header(await admin_login(api)))


async def not_found(api: Api) -> Response:
    return await api.client.get("/api/v1/no-such-route")


async def method_not_allowed(api: Api) -> Response:
    return await api.client.delete("/api/v1/auth/login")


async def payload_too_large(api: Api) -> Response:
    return await api.client.post("/api/v1/auth/login", json={"email": EMAIL, "password": "x" * 1_100_000})


async def validation_failed(api: Api) -> Response:
    return await api.client.post("/api/v1/auth/register", json=register_body(EMAIL, password="short"))


async def code_invalid(api: Api) -> Response:
    return await verify(api, "nobody@example.com", "123456")


async def code_expired(api: Api) -> Response:
    await register(api, EMAIL)
    with time_machine.travel(datetime.now(UTC) + timedelta(minutes=10, seconds=1)):
        return await verify(api, EMAIL, api.outbox.last_code(EMAIL))


async def code_locked(api: Api) -> Response:
    await register(api, EMAIL)
    code = api.outbox.last_code(EMAIL)
    for _ in range(5):
        await verify(api, EMAIL, wrong_code(code))
    return await verify(api, EMAIL, code)


async def not_staff(api: Api) -> Response:
    await sign_up(api, EMAIL)
    return await api.client.post("/api/v1/auth/admin/login", json={"email": EMAIL, "password": PASSWORD})


async def rate_limited(api: Api) -> Response:
    await register(api, EMAIL)  # starts the 60 s resend cool-down
    return await api.client.post("/api/v1/auth/verify-email/resend", json={"email": EMAIL})


async def load_seed(api: Api) -> None:
    async with api.app.state.engine.begin() as conn:
        await load_catalogue(conn, read_seed(api.app.state.settings.seed_data_dir))


async def premium_required(api: Api) -> Response:
    await load_seed(api)
    await plan_limits_on(api)
    tokens = (await sign_up(api, EMAIL))["tokens"]
    return await api.client.get("/api/v1/programs/ppl_6day", headers=bearer(tokens))


async def premium_signed_out(api: Api) -> Response:
    # API.md §7: a premium body without a token asks the phone to sign in, not to upgrade.
    await load_seed(api)
    await plan_limits_on(api)
    return await api.client.get("/api/v1/programs/ppl_6day")


async def session_replaced(api: Api) -> Response:
    first_device = (await sign_up(api, EMAIL))["tokens"]
    await login(api.client, EMAIL)  # the second device replaces the first
    return await api.client.post(
        "/api/v1/auth/refresh", json={"refresh_token": first_device["refresh_token"]}
    )


async def session_replaced_on_a_call(api: Api) -> Response:
    # API.md §4.6 item 5: also from any authenticated call, not only from refresh.
    first_device = (await sign_up(api, EMAIL))["tokens"]
    await login(api.client, EMAIL)
    return await api.client.get("/api/v1/me", headers=bearer(first_device))


CASES: list[tuple[int, str, Callable[[Api], Awaitable[Response]]]] = [
    (400, "bad_request", bad_request),
    (401, "unauthenticated", unauthenticated),
    (401, "token_expired", token_expired),
    (401, "token_reused", token_reused),
    (401, "session_replaced", session_replaced),
    (401, "session_replaced", session_replaced_on_a_call),
    (401, "unauthenticated", premium_signed_out),
    (401, "invalid_credentials", invalid_credentials),
    # No password exists before the code screen, so this looks exactly like a wrong password (API.md §3).
    (401, "invalid_credentials", unfinished_sign_up),
    (403, "account_suspended", account_suspended),
    (403, "account_suspended", suspended_refresh),
    (403, "csrf_failed", csrf_failed),
    (403, "premium_required", premium_required),
    (404, "not_found", not_found),
    (405, "method_not_allowed", method_not_allowed),
    (413, "payload_too_large", payload_too_large),
    (422, "validation_failed", validation_failed),
    (422, "code_invalid", code_invalid),
    # One answer for every code failure (API.md §2), so nothing tells a guesser why.
    (422, "code_invalid", code_expired),
    (422, "code_invalid", code_locked),
    (422, "not_staff", not_staff),
    (429, "rate_limited", rate_limited),
]


@pytest.mark.parametrize(("status", "code", "trigger"), CASES, ids=[case[2].__name__ for case in CASES])
async def test_error_body(
    api: Api, status: int, code: str, trigger: Callable[[Api], Awaitable[Response]]
) -> None:
    assert_error(await trigger(api), status, code)


async def test_rate_limited_says_when_to_retry(api: Api) -> None:
    response = await rate_limited(api)

    error = assert_error(response, 429, "rate_limited")
    assert int(response.headers["retry-after"]) == error["params"]["retry_after_s"] > 0


async def test_field_errors_are_copy_keys_by_path(api: Api) -> None:
    body = register_body("not-an-email", password="password", adult_confirmed=False)

    error = assert_error(await api.client.post("/api/v1/auth/register", json=body), 422, "validation_failed")

    assert error["fields"] == {
        "email": {"key": "errors.email_invalid", "params": {}},
        "password": {"key": "errors.password_common", "params": {}},
        "adult_confirmed": {"key": "errors.age_under_18", "params": {"min": 18}},
    }


async def test_wrong_current_password_is_a_field_error(api: Api) -> None:
    tokens = (await sign_up(api, EMAIL))["tokens"]
    body = {"current_password": "not-the-password", "new_password": "another-long-passphrase"}

    response = await api.client.post("/api/v1/auth/password/change", json=body, headers=bearer(tokens))

    error = assert_error(response, 422, "validation_failed")
    assert error["fields"] == {"current_password": {"key": "errors.password_wrong", "params": {}}}


async def test_non_json_body_is_415(api: Api) -> None:
    response = await api.client.post(
        "/api/v1/auth/login", content=b"email=a", headers={"Content-Type": "text/plain"}
    )

    assert_error(response, 415, "unsupported_media_type")
