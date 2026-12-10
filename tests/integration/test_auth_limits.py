"""Rate limits answer 429 + Retry-After (ARCHITECTURE §9), and the refresh edge cases."""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta

import pytest
import time_machine
from httpx import Response

from tests.conftest import Api
from tests.helpers import bearer, error_code, register_body, sign_up, verify_body
from tests.integration.test_auth import suspend

pytestmark = pytest.mark.integration

EMAIL = "asha@example.com"


def code_check_body(email: str) -> dict[str, object]:
    """Fits both endpoints: verify-email reads the sign-up fields, reset reads `new_password`."""
    return verify_body(email, "000000") | {"new_password": "brand-new-password-1"}


def assert_429(response: Response) -> None:
    assert response.status_code == 429, response.text
    assert error_code(response) == "rate_limited"
    assert int(response.headers["Retry-After"]) >= 1


async def post_many(api: Api, path: str, bodies: Sequence[Mapping[str, object]]) -> list[Response]:
    return [await api.client.post(path, json=body) for body in bodies]


def emails(count: int) -> list[str]:
    return [f"person{n}@example.com" for n in range(count)]


@pytest.mark.parametrize("path", ["/api/v1/auth/verify-email", "/api/v1/auth/password/reset"])
async def test_code_checks_per_ip(api: Api, path: str) -> None:
    bodies = [code_check_body(email) for email in emails(21)]

    responses = await post_many(api, path, bodies)

    assert all(response.status_code == 422 for response in responses[:20])
    assert_429(responses[20])


@pytest.mark.parametrize("path", ["/api/v1/auth/verify-email", "/api/v1/auth/password/reset"])
async def test_code_checks_per_email(api: Api, path: str) -> None:
    responses = await post_many(api, path, [code_check_body(EMAIL)] * 11)

    assert all(response.status_code == 422 for response in responses[:10])
    assert_429(responses[10])


async def test_register_per_ip(api: Api) -> None:
    responses = await post_many(api, "/api/v1/auth/register", [register_body(email) for email in emails(6)])

    assert all(response.status_code == 202 for response in responses[:5])
    assert_429(responses[5])


async def test_forgot_per_ip(api: Api) -> None:
    responses = await post_many(api, "/api/v1/auth/password/forgot", [{"email": e} for e in emails(6)])

    assert all(response.status_code == 202 for response in responses[:5])
    assert_429(responses[5])


async def test_code_sends_per_ip(api: Api) -> None:
    responses = await post_many(api, "/api/v1/auth/verify-email/resend", [{"email": e} for e in emails(21)])

    assert all(response.status_code == 202 for response in responses[:20])
    assert_429(responses[20])


async def test_password_change_per_user(api: Api) -> None:
    headers = bearer((await sign_up(api, EMAIL))["tokens"])
    body = {"current_password": "not-my-password", "new_password": "brand-new-password-1"}

    responses = [
        await api.client.post("/api/v1/auth/password/change", headers=headers, json=body) for _ in range(6)
    ]

    assert all(response.status_code == 422 for response in responses[:5])
    assert_429(responses[5])


async def test_refresh_with_an_expired_refresh_token(api: Api) -> None:
    tokens = (await sign_up(api, EMAIL))["tokens"]

    with time_machine.travel(datetime.now(UTC) + timedelta(days=31)):
        response = await api.client.post(
            "/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
        )

    assert response.status_code == 401
    assert error_code(response) == "token_expired"


async def test_refresh_for_a_suspended_account(api: Api) -> None:
    tokens = (await sign_up(api, EMAIL))["tokens"]
    await suspend(api, EMAIL)

    response = await api.client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})

    assert response.status_code == 403
    assert error_code(response) == "account_suspended"
