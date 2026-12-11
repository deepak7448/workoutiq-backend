"""Google Play Billing (DECISIONS D-4).

- A purchase's state comes from the Android Publisher API (`purchases.subscriptionsv2.get`), signed in as our
  service account (google-auth), never from the phone.
- Real-time developer notifications arrive as Pub/Sub pushes with an OIDC token that Google signs; the token
  must name our push audience and the service account the push subscription uses.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, Protocol
from urllib.parse import quote

import httpx
import jwt
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request
from google.oauth2 import service_account

from app.clients.stores import NotificationRefused, Status, StorePurchase, StoreUnavailable
from app.core.config import Settings

PUBLISHER_API = "https://androidpublisher.googleapis.com/androidpublisher/v3/applications"
PUBLISHER_SCOPE = "https://www.googleapis.com/auth/androidpublisher"
# Google's signing keys for the OIDC tokens on Pub/Sub pushes.
GOOGLE_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = ("accounts.google.com", "https://accounts.google.com")
TIMEOUT_S = 10

# subscriptionsv2 states. SUBSCRIPTION_STATE_PENDING (not paid yet) is missing on purpose: not a purchase.
STATES: dict[str, Status] = {
    "SUBSCRIPTION_STATE_ACTIVE": "active",
    "SUBSCRIPTION_STATE_IN_GRACE_PERIOD": "in_grace",
    "SUBSCRIPTION_STATE_ON_HOLD": "on_hold",
    "SUBSCRIPTION_STATE_PAUSED": "on_hold",  # no access while paused, like a hold
    "SUBSCRIPTION_STATE_CANCELED": "cancelled",
    "SUBSCRIPTION_STATE_EXPIRED": "expired",
    "SUBSCRIPTION_STATE_PENDING_PURCHASE_CANCELED": "expired",
}


class PlayBilling(Protocol):
    package_name: str

    async def fetch(self, purchase_token: str) -> StorePurchase | None:
        """None: not a subscription purchase of this app (or not paid yet)."""

    async def check_push(self, authorization: str | None) -> None:
        """Raises NotificationRefused unless the push carries Google's token for our subscription."""


class Credentials(Protocol):
    """The part of google-auth's service-account credentials used here."""

    token: str | None

    @property
    def valid(self) -> bool: ...

    def refresh(self, request: Request) -> None: ...


class SigningKeys(Protocol):
    """The part of PyJWT's PyJWKClient used here."""

    def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK: ...


def purchase_from(body: dict[str, Any]) -> StorePurchase | None:
    """A subscriptionsv2 resource → StorePurchase."""
    status = STATES.get(body.get("subscriptionState", ""))
    items = body.get("lineItems") or []
    if status is None or not items:
        return None
    item = max(items, key=lambda line: datetime.fromisoformat(line["expiryTime"]))
    return StorePurchase(
        store_product_id=item["productId"],
        status=status,
        started_at=datetime.fromisoformat(body["startTime"]),
        current_period_end=datetime.fromisoformat(item["expiryTime"]),
        auto_renews=bool(item.get("autoRenewingPlan", {}).get("autoRenewEnabled")),
        environment="sandbox" if "testPurchase" in body else "production",
        account_id=body.get("externalAccountIdentifiers", {}).get("obfuscatedExternalAccountId"),
    )


class GooglePlayBilling:
    def __init__(
        self,
        package_name: str,
        credentials: Credentials,
        push_audience: str,
        push_service_account: str,
        http: httpx.AsyncClient,
        signing_keys: SigningKeys,
    ) -> None:
        self.package_name = package_name
        self.credentials = credentials
        self.push_audience = push_audience
        self.push_service_account = push_service_account
        self.http = http
        self.signing_keys = signing_keys

    async def fetch(self, purchase_token: str) -> StorePurchase | None:
        url = (
            f"{PUBLISHER_API}/{quote(self.package_name, safe='')}/purchases/subscriptionsv2/tokens/"
            f"{quote(purchase_token, safe='')}"
        )
        try:
            headers = {"Authorization": f"Bearer {await self.access_token()}"}
            response = await self.http.get(url, headers=headers)
        except (httpx.HTTPError, GoogleAuthError):
            # The error's text can hold the URL, and so the purchase token: none of it is kept.
            raise StoreUnavailable from None
        if response.status_code in (400, 404, 410):  # unknown, malformed or long-expired token
            return None
        if response.status_code != 200:
            raise StoreUnavailable(response.status_code)
        try:
            return purchase_from(response.json())
        except (ValueError, KeyError, TypeError, AttributeError):
            # An answer we can't read (not JSON, a missing time): treated as an outage, not as "no purchase".
            raise StoreUnavailable from None

    async def access_token(self) -> str:
        if not self.credentials.valid:
            # google-auth refreshes over `requests`, which blocks: off the event loop.
            await asyncio.to_thread(self.credentials.refresh, Request())
        return self.credentials.token or ""

    async def check_push(self, authorization: str | None) -> None:
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise NotificationRefused
        try:
            # PyJWKClient caches Google's keys; a fetch (rare) blocks, so off the event loop.
            key = await asyncio.to_thread(self.signing_keys.get_signing_key_from_jwt, token)
            claims = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                audience=self.push_audience,
                issuer=GOOGLE_ISSUERS,
                options={"require": ["exp", "iat", "iss", "aud", "email"]},
            )
        except jwt.PyJWKClientConnectionError:
            raise StoreUnavailable from None
        except jwt.PyJWTError:
            raise NotificationRefused from None
        if claims["email"] != self.push_service_account or claims.get("email_verified") is not True:
            raise NotificationRefused


@asynccontextmanager
async def play_billing_client(settings: Settings) -> AsyncIterator[GooglePlayBilling | None]:
    """None when Google Play isn't set up (PLAY_* unset)."""
    if not settings.play_package_name:
        yield None
        return
    key = settings.play_service_account_json
    credentials = service_account.Credentials.from_service_account_info(  # type: ignore[no-untyped-call]
        json.loads(key.get_secret_value() if key else "{}"), scopes=[PUBLISHER_SCOPE]
    )
    signing_keys = jwt.PyJWKClient(GOOGLE_JWKS_URL, timeout=TIMEOUT_S)
    async with httpx.AsyncClient(timeout=TIMEOUT_S) as http:
        yield GooglePlayBilling(
            settings.play_package_name,
            credentials,
            settings.play_push_audience or "",
            settings.play_push_service_account or "",
            http,
            signing_keys,
        )
