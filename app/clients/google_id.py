"""Google sign-in (DECISIONS D-7): the OAuth code flow, run by this server with its own client secret.

Google sends the browser back here with a one-time code. The server trades it for an ID token: a JWT Google
signs, which must name our own client id as its audience, or a token made for another app could sign in here.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlencode

import httpx
import jwt
import structlog

from app.clients.play_billing import GOOGLE_ISSUERS, GOOGLE_JWKS_URL, TIMEOUT_S, SigningKeys
from app.core.config import Settings

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 (an address)

log = structlog.get_logger()


class GoogleRefused(Exception):
    """Not a code or token Google made for this app, or an expired one."""


class GoogleUnavailable(Exception):
    """Google can't be reached, or refuses our client id and secret."""


@dataclass(frozen=True)
class GoogleAccount:
    subject: str  # Google's id for the person; their email can change, this can't
    email: str
    # Google runs this mailbox (Gmail or Workspace), so the person reads it today. For an address at another
    # provider Google only checked it once, and it can have a new owner since (Google's own advice).
    owns_email: bool


class GoogleSignIn(Protocol):
    def page(self, state: str, challenge: str) -> str:
        """The address of Google's account page. `state` and the code come back to our callback."""

    async def account(self, code: str, verifier: str) -> GoogleAccount:
        """Whose the code is. Raises GoogleRefused or GoogleUnavailable."""


class GoogleSignInClient:
    def __init__(
        self,
        client_id: str,
        client_secret: str,
        redirect_url: str,
        http: httpx.AsyncClient,
        signing_keys: SigningKeys,
    ) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.redirect_url = redirect_url
        self.http = http
        self.signing_keys = signing_keys

    def page(self, state: str, challenge: str) -> str:
        return f"{AUTH_URL}?" + urlencode(
            {
                "response_type": "code",
                "client_id": self.client_id,
                "redirect_uri": self.redirect_url,
                "scope": "openid email",
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "prompt": "select_account",  # never silently the account the browser used last
            }
        )

    async def account(self, code: str, verifier: str) -> GoogleAccount:
        return await self.check(await self.id_token(code, verifier))

    async def id_token(self, code: str, verifier: str) -> str:
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "redirect_uri": self.redirect_url,
        }
        try:
            response = await self.http.post(TOKEN_URL, data=form)
            answer = response.json()
        except (httpx.HTTPError, ValueError):
            raise GoogleUnavailable from None
        if response.status_code == 200 and isinstance(answer.get("id_token"), str):
            return str(answer["id_token"])
        if answer.get("error") == "invalid_grant":
            raise GoogleRefused
        # Usually a wrong GOOGLE_CLIENT_SECRET; Google's error name holds nothing personal.
        log.error("google_sign_in_refused_us", status=response.status_code, error=answer.get("error"))
        raise GoogleUnavailable

    async def check(self, id_token: str) -> GoogleAccount:
        try:
            # PyJWKClient caches Google's keys; a fetch (rare) blocks, so off the event loop.
            key = await asyncio.to_thread(self.signing_keys.get_signing_key_from_jwt, id_token)
            claims = jwt.decode(
                id_token,
                key.key,
                algorithms=["RS256"],
                audience=self.client_id,
                issuer=GOOGLE_ISSUERS,
                options={"require": ["exp", "iat", "iss", "aud", "sub", "email"]},
            )
        except jwt.PyJWKClientConnectionError:
            raise GoogleUnavailable from None
        except jwt.PyJWTError:
            raise GoogleRefused from None
        email = str(claims["email"]).lower()
        return GoogleAccount(
            subject=claims["sub"],
            email=email,
            owns_email=claims.get("email_verified") is True
            and (email.endswith("@gmail.com") or bool(claims.get("hd"))),
        )


@asynccontextmanager
async def google_sign_in_client(settings: Settings) -> AsyncIterator[GoogleSignInClient | None]:
    """None while Google sign-in isn't set up: it needs all three GOOGLE_* settings."""
    secret = settings.google_client_secret
    if not (settings.google_client_id and secret and settings.google_redirect_url):
        yield None
        return
    async with httpx.AsyncClient(timeout=TIMEOUT_S) as http:
        yield GoogleSignInClient(
            settings.google_client_id,
            secret.get_secret_value(),
            settings.google_redirect_url,
            http,
            jwt.PyJWKClient(GOOGLE_JWKS_URL, timeout=TIMEOUT_S),
        )
