"""Small steps the auth tests share."""

from typing import Any

from httpx import AsyncClient, Response

from tests.conftest import Api

PASSWORD = "correct-horse-battery"  # long and not in the common list


def register_body(email: str, **changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "email": email,
        "password": PASSWORD,
        "full_name": "Asha",
        "adult_confirmed": True,
        "accepted": {"terms": "v1", "privacy_notice": "v1"},
    }
    return body | changes


async def register(api: Api, email: str) -> Response:
    return await api.client.post("/api/v1/auth/register", json=register_body(email))


def verify_body(email: str, code: str, **changes: Any) -> dict[str, Any]:
    """The code screen sends the code with everything the register screen collected."""
    return register_body(email, **changes) | {"code": code}


async def verify_email(api: Api, email: str, **changes: Any) -> dict[str, Any]:
    """Enters the last code sent to `email`. Returns the `{user, tokens}` body."""
    request = verify_body(email, api.outbox.last_code(email), **changes)
    response = await api.client.post("/api/v1/auth/verify-email", json=request)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def sign_up(api: Api, email: str) -> dict[str, Any]:
    assert (await register(api, email)).status_code == 202
    return await verify_email(api, email)


def bearer(tokens: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


async def login(client: AsyncClient, email: str, password: str = PASSWORD) -> Response:
    return await client.post("/api/v1/auth/login", json={"email": email, "password": password})


def error_code(response: Response) -> str:
    code: str = response.json()["error"]["code"]
    return code
