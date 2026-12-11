"""The App Store (DECISIONS D-4), through Apple's app-store-server-library.

- Signed transactions (from the phone) and App Store Server Notifications V2 are JWS whose certificate chain
  must lead to Apple's root certificate (`app/core/data/AppleRootCA-G3.cer`) and name our bundle id.
- A subscription's state comes from the App Store Server API (Get All Subscription Statuses), never from the
  phone. The library's checks are CPU work and, with online checks, blocking OCSP calls: they run in a thread.
"""

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

import httpx
from appstoreserverlibrary.api_client import APIException, AsyncAppStoreServerAPIClient
from appstoreserverlibrary.models.AutoRenewStatus import AutoRenewStatus
from appstoreserverlibrary.models.Environment import Environment as AppleEnvironment
from appstoreserverlibrary.models.LastTransactionsItem import LastTransactionsItem
from appstoreserverlibrary.models.StatusResponse import StatusResponse
from appstoreserverlibrary.models.Type import Type
from appstoreserverlibrary.signed_data_verifier import (
    SignedDataVerifier,
    VerificationException,
    VerificationStatus,
)

from app.clients.stores import Environment, NotificationRefused, Status, StorePurchase, StoreUnavailable
from app.core.config import Settings

ROOT_CERTIFICATE = Path(__file__).resolve().parents[1] / "core" / "data" / "AppleRootCA-G3.cer"
APPLE_ENVIRONMENTS: dict[Environment, AppleEnvironment] = {
    "sandbox": AppleEnvironment.SANDBOX,
    "production": AppleEnvironment.PRODUCTION,
}
# The status API's codes. 3 = billing retry: no access until the payment goes through (our on_hold).
STATUSES: dict[int, Status] = {1: "active", 2: "expired", 3: "on_hold", 4: "in_grace", 5: "revoked"}


@dataclass(frozen=True)
class AppStoreNotice:
    """A checked App Store Server Notification."""

    notification_id: str  # notificationUUID
    notification_type: str  # e.g. DID_RENEW, REFUND
    subtype: str | None  # e.g. AUTO_RENEW_DISABLED
    original_transaction_id: str | None
    environment: Environment


class AppStore(Protocol):
    async def purchase_of(self, signed_transaction: str) -> tuple[str, StorePurchase] | None:
        """(originalTransactionId, state) of a signed transaction from the phone; None when it isn't a
        subscription of this app."""

    async def fetch(self, original_transaction_id: str, environment: Environment) -> StorePurchase | None: ...

    async def notice_of(self, signed_payload: str) -> AppStoreNotice:
        """Raises NotificationRefused when the signature chain or the app doesn't check out."""


class StatusApi(Protocol):
    """The part of the library's AsyncAppStoreServerAPIClient used here."""

    async def get_all_subscription_statuses(self, any_transaction_id: str) -> StatusResponse: ...


def millis(value: int | None) -> datetime:
    return datetime.fromtimestamp((value or 0) / 1000, UTC)


class AppleAppStore:
    def __init__(
        self, verifiers: dict[Environment, SignedDataVerifier], status_apis: Mapping[Environment, StatusApi]
    ) -> None:
        # Production holds sandbox too: App Review buys with sandbox accounts in the production app.
        self.verifiers = verifiers
        self.status_apis = status_apis

    def first_valid[T](self, decode: Callable[[SignedDataVerifier], T]) -> tuple[T, Environment]:
        """Tries each environment's verifier; each refuses a JWS from another environment."""
        for environment, verifier in self.verifiers.items():
            try:
                return decode(verifier), environment
            except VerificationException as exc:
                if exc.status != VerificationStatus.INVALID_ENVIRONMENT:
                    raise
        raise VerificationException(VerificationStatus.INVALID_ENVIRONMENT)

    async def checked[T](self, decode: Callable[[SignedDataVerifier], T]) -> tuple[T, Environment] | None:
        """None when the JWS doesn't check out; StoreUnavailable when an online check couldn't run."""
        try:
            return await asyncio.to_thread(self.first_valid, decode)
        except VerificationException as exc:
            if exc.status == VerificationStatus.RETRYABLE_VERIFICATION_FAILURE:
                raise StoreUnavailable from None
            return None

    async def purchase_of(self, signed_transaction: str) -> tuple[str, StorePurchase] | None:
        found = await self.checked(lambda v: v.verify_and_decode_signed_transaction(signed_transaction))
        if found is None:
            return None
        transaction, environment = found
        if transaction.type != Type.AUTO_RENEWABLE_SUBSCRIPTION or not transaction.originalTransactionId:
            return None
        purchase = await self.fetch(transaction.originalTransactionId, environment)
        return (transaction.originalTransactionId, purchase) if purchase else None

    async def fetch(self, original_transaction_id: str, environment: Environment) -> StorePurchase | None:
        try:
            response = await self.status_apis[environment].get_all_subscription_statuses(
                original_transaction_id
            )
        except APIException as exc:
            if exc.http_status_code in (400, 404):  # not a transaction of this app
                return None
            raise StoreUnavailable(exc.http_status_code) from None
        except httpx.HTTPError:
            raise StoreUnavailable from None
        for group in response.data or []:
            for item in group.lastTransactions or []:
                if item.originalTransactionId != original_transaction_id:
                    continue
                try:
                    return await asyncio.to_thread(self.purchase_from, item, environment)
                except VerificationException:
                    raise StoreUnavailable from None  # Apple's own answer didn't check out: try later
        return None

    def purchase_from(self, item: LastTransactionsItem, environment: Environment) -> StorePurchase | None:
        status = STATUSES.get(item.rawStatus or 0)
        if status is None or not item.signedTransactionInfo or not item.signedRenewalInfo:
            return None
        verifier = self.verifiers[environment]
        transaction = verifier.verify_and_decode_signed_transaction(item.signedTransactionInfo)
        renewal = verifier.verify_and_decode_renewal_info(item.signedRenewalInfo)
        auto_renews = renewal.autoRenewStatus == AutoRenewStatus.ON
        if status == "active" and not auto_renews:
            status = "cancelled"  # renewal turned off: Premium until the period ends
        period_end = transaction.expiresDate
        if status == "in_grace" and renewal.gracePeriodExpiresDate:
            period_end = renewal.gracePeriodExpiresDate
        return StorePurchase(
            store_product_id=transaction.productId or "",
            status=status,
            started_at=millis(transaction.originalPurchaseDate),
            current_period_end=millis(period_end),
            auto_renews=auto_renews,
            environment=environment,
            account_id=transaction.appAccountToken,
        )

    async def notice_of(self, signed_payload: str) -> AppStoreNotice:
        found = await self.checked(lambda v: v.verify_and_decode_notification(signed_payload))
        if found is None or not found[0].notificationUUID:
            raise NotificationRefused
        notification, environment = found
        signed_transaction = notification.data.signedTransactionInfo if notification.data else None
        original_transaction_id = None
        if signed_transaction:
            verifier = self.verifiers[environment]
            try:
                transaction = await asyncio.to_thread(
                    verifier.verify_and_decode_signed_transaction, signed_transaction
                )
            except VerificationException:
                raise NotificationRefused from None
            original_transaction_id = transaction.originalTransactionId
        return AppStoreNotice(
            notification_id=found[0].notificationUUID,
            notification_type=notification.rawNotificationType or "",
            subtype=notification.rawSubtype,
            original_transaction_id=original_transaction_id,
            environment=environment,
        )


@asynccontextmanager
async def app_store_client(settings: Settings) -> AsyncIterator[AppleAppStore | None]:
    """None when the App Store isn't set up (APPSTORE_* unset)."""
    bundle_id = settings.appstore_bundle_id
    if not bundle_id:
        yield None
        return
    root = ROOT_CERTIFICATE.read_bytes()
    environments: list[Environment] = ["sandbox"]
    if settings.appstore_environment == "production":
        environments.insert(0, "production")
    private_key = settings.appstore_private_key
    key = private_key.get_secret_value().encode() if private_key else b""
    key_id, issuer_id = settings.appstore_key_id or "", settings.appstore_issuer_id or ""
    verifiers = {
        env: SignedDataVerifier(
            [root], True, APPLE_ENVIRONMENTS[env], bundle_id, settings.appstore_app_apple_id
        )
        for env in environments
    }
    status_apis = {
        env: AsyncAppStoreServerAPIClient(key, key_id, issuer_id, bundle_id, APPLE_ENVIRONMENTS[env])
        for env in environments
    }
    try:
        yield AppleAppStore(verifiers, status_apis)
    finally:
        for api in status_apis.values():
            await api.async_close()  # type: ignore[no-untyped-call]
