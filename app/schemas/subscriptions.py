"""Subscriptions (API.md §15). The phone sends only the store's proof of a purchase; the plan, status and
dates always come from the store's server (spec §26), so no request here can carry them."""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.errors import field_error
from app.core.messages import FieldError
from app.schemas.catalogue import Key

Store = Literal["google_play", "app_store"]
SubscriptionStatus = Literal["active", "in_grace", "on_hold", "cancelled", "expired", "refunded", "revoked"]
# Parsing bounds: a Play purchase token is a few hundred characters; a StoreKit 2 signed transaction (a JWS
# with its three certificates) a few KB.
MAX_PURCHASE_TOKEN = 2_000
MAX_SIGNED_TRANSACTION = 20_000
MAX_RESTORE = 20
PurchaseToken = Annotated[str, Field(min_length=1, max_length=MAX_PURCHASE_TOKEN)]
SignedTransaction = Annotated[str, Field(min_length=1, max_length=MAX_SIGNED_TRANSACTION)]


class PurchaseProof(BaseModel):
    """One flat body for both stores, so a 422 names the body's own field. `store` says which proof it
    carries: `purchase_token` (Google Play Billing's purchaseToken) or `signed_transaction` (StoreKit 2's
    jwsRepresentation)."""

    model_config = ConfigDict(extra="forbid")

    store: Store
    product_key: Key  # the subscription.json price id the phone showed; the store's own product counts
    purchase_token: PurchaseToken | None = None
    signed_transaction: SignedTransaction | None = None

    def proof(self) -> str:
        proof: str = the_one_proof(self, "purchase_token", "signed_transaction")
        return proof


class RestoreRequest(BaseModel):
    """ "Restore purchases": the proofs of the past purchases the store app lists (1 to 20)."""

    model_config = ConfigDict(extra="forbid")

    store: Store
    purchase_tokens: list[PurchaseToken] | None = Field(None, min_length=1, max_length=MAX_RESTORE)
    signed_transactions: list[SignedTransaction] | None = Field(None, min_length=1, max_length=MAX_RESTORE)

    def proofs(self) -> list[str]:
        """Each proof once, in the order sent: a repeat would only cost another store call."""
        proofs: list[str] = the_one_proof(self, "purchase_tokens", "signed_transactions")
        return list(dict.fromkeys(proofs))


def the_one_proof(body: PurchaseProof | RestoreRequest, play_field: str, app_store_field: str) -> Any:
    """The field `store` asks for; a 422 naming it when it is missing, or naming the other store's field when
    that one is sent."""
    google = body.store == "google_play"
    wanted, other = (play_field, app_store_field) if google else (app_store_field, play_field)
    if getattr(body, other) is not None:
        raise field_error(other, FieldError.FIELD_INVALID)
    value = getattr(body, wanted)
    if value is None:
        raise field_error(wanted, FieldError.FIELD_REQUIRED)
    return value


class Subscription(BaseModel):
    """The account's plan and its subscription (the one giving access, else the latest). Times are UTC
    instants; the phone shows its local date."""

    plan: Literal["free", "premium"]
    status: SubscriptionStatus | None
    store: Store | None
    product_key: str | None
    started_at: datetime | None  # when the subscription was first bought
    renews_on: datetime | None  # set while it gives access and renews by itself
    access_until: datetime | None  # set while it gives access


class StoreProduct(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    key: str
    period: Literal["month", "year"]
    play_product_id: str | None
    app_store_product_id: str | None


class SubscriptionPlan(BaseModel):
    id: Literal["premium"]
    products: list[StoreProduct]


# --- webhooks ---


class PubSubMessage(BaseModel):
    data: str = Field(max_length=64_000)  # base64 of the developer notification
    message_id: str = Field(alias="messageId", min_length=1, max_length=128)


class PubSubPush(BaseModel):
    """A Pub/Sub push delivery (Google Play Real-time developer notifications)."""

    message: PubSubMessage


class AppStoreNotification(BaseModel):
    """An App Store Server Notification V2."""

    signed_payload: str = Field(alias="signedPayload", min_length=1, max_length=100_000)


class PlaySubscriptionNotice(BaseModel):
    notification_type: int = Field(alias="notificationType")
    purchase_token: str = Field(alias="purchaseToken", max_length=MAX_PURCHASE_TOKEN)


class PlayVoidedNotice(BaseModel):
    purchase_token: str = Field(alias="purchaseToken", max_length=MAX_PURCHASE_TOKEN)
    product_type: int = Field(alias="productType")  # 1 = subscription


class PlayDeveloperNotification(BaseModel):
    """The JSON inside a Pub/Sub message's `data`."""

    package_name: str = Field(alias="packageName")
    subscription_notification: PlaySubscriptionNotice | None = Field(None, alias="subscriptionNotification")
    voided_purchase_notification: PlayVoidedNotice | None = Field(None, alias="voidedPurchaseNotification")
