"""GoogleSignInClient: only a live token Google signed for this app is accepted."""

import time
from typing import Any
from urllib.parse import parse_qs, parse_qsl, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from pydantic import SecretStr

from app.clients.google_id import (
    GoogleAccount,
    GoogleRefused,
    GoogleSignInClient,
    GoogleUnavailable,
    google_sign_in_client,
)
from app.core.config import Settings
from tests.store_signing import google_key, google_oidc_token

CLIENT_ID = "web-client.apps.googleusercontent.com"
REDIRECT = "https://api.example.com/api/v1/auth/google/callback"


class Keys:
    def __init__(self, key: RSAPrivateKey) -> None:
        self.jwk = jwt.PyJWK.from_dict(
            jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True) | {"alg": "RS256"}
        )

    def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK:
        return self.jwk


class NoConnection:
    def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK:
        raise jwt.PyJWKClientConnectionError("offline")


def client(keys: Any, answer: httpx.Response | Exception | None = None) -> GoogleSignInClient:
    """With Google's token address answering `answer`; `sent` keeps the forms it got."""

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(dict(parse_qsl(request.content.decode())))
        if isinstance(answer, Exception):
            raise answer
        assert answer is not None
        return answer

    sent.clear()
    http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    return GoogleSignInClient(CLIENT_ID, "test-only-secret", REDIRECT, http, keys)


sent: list[dict[str, str]] = []


@pytest.fixture(scope="module")
def key() -> RSAPrivateKey:
    return google_key()


def token(key: RSAPrivateKey, **claims: Any) -> str:
    return google_oidc_token(key, **{"aud": CLIENT_ID, "sub": "g-1", "email": "Asha@gmail.com"} | claims)


async def test_a_real_token_names_the_person(key: RSAPrivateKey) -> None:
    assert await client(Keys(key)).check(token(key)) == GoogleAccount(
        "g-1", "asha@gmail.com", owns_email=True
    )


@pytest.mark.parametrize(
    ("claims", "owns"),
    [
        ({"email": "asha@company.com", "hd": "company.com"}, True),
        ({"email": "asha@yahoo.com"}, False),
        ({"email": "asha@notgmail.com"}, False),
        ({"email_verified": False}, False),
    ],
)
async def test_google_speaks_only_for_mailboxes_it_runs(
    key: RSAPrivateKey, claims: dict[str, Any], owns: bool
) -> None:
    account = await client(Keys(key)).check(token(key, **claims))

    assert account.owns_email is owns


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": "another-app.apps.googleusercontent.com"},
        {"iss": "https://evil.example.com"},
        {"exp": int(time.time()) - 60},
    ],
)
async def test_other_tokens_are_refused(key: RSAPrivateKey, claims: dict[str, Any]) -> None:
    with pytest.raises(GoogleRefused):
        await client(Keys(key)).check(token(key, **claims))


async def test_a_token_signed_by_someone_else_is_refused(key: RSAPrivateKey) -> None:
    with pytest.raises(GoogleRefused):
        await client(Keys(key)).check(token(google_key()))


async def test_no_signing_keys_is_an_outage_not_a_refusal(key: RSAPrivateKey) -> None:
    with pytest.raises(GoogleUnavailable):
        await client(NoConnection()).check(token(key))


def test_googles_page_gets_our_state_and_never_our_secret() -> None:
    page = urlsplit(client(NoConnection()).page("the-state", "the-challenge"))

    query = parse_qs(page.query)
    assert (page.scheme, page.netloc) == ("https", "accounts.google.com")
    assert query["state"] == ["the-state"]
    assert (query["code_challenge"], query["code_challenge_method"]) == (["the-challenge"], ["S256"])
    assert query["redirect_uri"] == [REDIRECT]
    assert "test-only-secret" not in page.query


async def test_the_code_is_traded_for_the_person(key: RSAPrivateKey) -> None:
    google = client(Keys(key), httpx.Response(200, json={"id_token": token(key)}))

    assert (await google.account("the-code", "the-verifier")).subject == "g-1"
    assert sent[0]["code"] == "the-code"
    assert sent[0]["code_verifier"] == "the-verifier"
    assert sent[0]["client_secret"] == "test-only-secret"


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (httpx.Response(400, json={"error": "invalid_grant"}), GoogleRefused),
        (httpx.Response(401, json={"error": "invalid_client"}), GoogleUnavailable),
        (httpx.Response(502, text="<html>"), GoogleUnavailable),
        (httpx.ConnectTimeout("slow"), GoogleUnavailable),
    ],
)
async def test_a_failed_trade(
    key: RSAPrivateKey, answer: httpx.Response | Exception, error: type[Exception]
) -> None:
    with pytest.raises(error):
        await client(Keys(key), answer).account("the-code", "the-verifier")


@pytest.mark.parametrize("missing", ["google_client_id", "google_client_secret", "google_redirect_url"])
async def test_it_is_off_until_all_three_settings_are_there(settings: Settings, missing: str) -> None:
    values = {
        "google_client_id": CLIENT_ID,
        "google_client_secret": SecretStr("test-only-secret"),
        "google_redirect_url": REDIRECT,
    }
    async with google_sign_in_client(settings.model_copy(update=values)) as google:
        assert google is not None
    async with google_sign_in_client(settings.model_copy(update=values | {missing: None})) as google:
        assert google is None
