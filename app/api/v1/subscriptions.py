"""Subscriptions and the stores' webhooks (API.md §15). Premium comes only from what a store's server confirms
(spec §26); the phone sends the store's proof of a purchase, never a plan or a status."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header

from app.api.deps import (
    CurrentUser,
    IdempotencyKey,
    RedisDep,
    SubscriptionsServiceDep,
    count_purchase_checks,
    current_user,
    personal_reads,
    purchase_limit,
    rate_limit,
    webhook_gate,
    webhook_refusals,
)
from app.api.idempotency import remember_key, stored_status
from app.schemas.subscriptions import (
    AppStoreNotification,
    PubSubPush,
    PurchaseProof,
    RestoreRequest,
    Subscription,
    SubscriptionPlan,
)

router = APIRouter(prefix="/api/v1/subscriptions", tags=["subscriptions"])
# Before a route's rate limit, so the limit counts per person (ARCHITECTURE §9); /plans is public.
signed_in = Depends(current_user)
webhooks_router = APIRouter(prefix="/api/v1/webhooks", tags=["webhooks"])


@router.get("/plans", status_code=200, dependencies=[Depends(rate_limit("public", 300, 60))])
async def plans(subscriptions: SubscriptionsServiceDep) -> list[SubscriptionPlan]:
    """The products to buy, with each store's product id (null until set up). Prices come from the store."""
    return await subscriptions.plans()


@router.get("/me", status_code=200, dependencies=[signed_in, personal_reads])
async def my_subscription(caller: CurrentUser, subscriptions: SubscriptionsServiceDep) -> Subscription:
    return await subscriptions.state(caller.user.id)


@router.post("/verify", status_code=200, dependencies=[signed_in, purchase_limit])
async def verify(
    body: PurchaseProof,
    idempotency_key: IdempotencyKey,
    caller: CurrentUser,
    subscriptions: SubscriptionsServiceDep,
    redis: RedisDep,
) -> Subscription:
    """Checks the purchase with the store's server and links it to this account. 422 `purchase_invalid` when
    the store doesn't confirm it; 409 `purchase_linked_elsewhere` when it is another account's. A repeat
    (same key and body) checks again: the store is the truth, and the purchase is stored once."""
    body_json = body.model_dump_json()
    await stored_status(redis, caller.user.id, "purchase", idempotency_key, body_json)  # 422 on a reused key
    state = await subscriptions.verify(caller.user.id, body)
    await remember_key(redis, caller.user.id, "purchase", idempotency_key, body_json, 200)
    return state


@router.post("/restore", status_code=200, dependencies=[signed_in])
async def restore(
    body: RestoreRequest, caller: CurrentUser, subscriptions: SubscriptionsServiceDep, redis: RedisDep
) -> Subscription | None:
    """The app's "Restore purchases": links every purchase the store confirms; null when it confirms none.
    Each purchase sent counts against the person's purchase checks (one store call each)."""
    await count_purchase_checks(redis, caller.user.id, len(body.proofs()))
    return await subscriptions.restore(caller.user.id, body)


@webhooks_router.post("/google-play", status_code=204, dependencies=[webhook_refusals])
async def google_play(
    body: PubSubPush,
    subscriptions: SubscriptionsServiceDep,
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    """Pub/Sub push of a Real-time developer notification. 401 unless Google's OIDC token names our push
    audience and service account; a message seen before is acknowledged and ignored."""
    await subscriptions.google_notification(authorization, body)


@webhooks_router.post("/app-store", status_code=200, dependencies=[webhook_gate, webhook_refusals])
async def app_store(body: AppStoreNotification, subscriptions: SubscriptionsServiceDep) -> None:
    """App Store Server Notification V2. 401 unless its signature chain leads to Apple's root; a
    notificationUUID seen before is acknowledged and ignored."""
    await subscriptions.apple_notification(body)
