"""Subscriptions (BUILD_PLAN phase 8, API.md §15): Premium only from what the store's server says, the
state machine, webhooks (forged, repeated), one purchase per account, and every Premium check following it.
The stores are the fakes in tests/fakes.py; tests never touch the network."""

import asyncio
import base64
import hashlib
import json
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import Response
from sqlalchemy import func, select, text, update

from app.clients.app_store import AppStoreNotice
from app.clients.stores import Environment, Status, StorePurchase
from app.models.billing import Subscription, SubscriptionEvent
from app.models.configuration import ConfigKey
from app.services import rate_limit
from app.worker.jobs.subscriptions import reconcile_subscriptions
from tests.conftest import Api
from tests.fakes import FakePlayBilling
from tests.helpers import coach_chat, error_code, plan_limits_on, save_config, signed_in
from tests.integration.test_workouts import my_id

VERIFY = "/api/v1/subscriptions/verify"
RESTORE = "/api/v1/subscriptions/restore"
MINE = "/api/v1/subscriptions/me"
GOOGLE_HOOK = "/api/v1/webhooks/google-play"
APPLE_HOOK = "/api/v1/webhooks/app-store"
TOKEN = "play-purchase-token-1"
# Google's notification types (Real-time developer notifications).
RECOVERED, RENEWED, CANCELED, PURCHASED, ON_HOLD, IN_GRACE, REVOKED, EXPIRED = 1, 2, 3, 4, 5, 6, 12, 13


def store_says(
    status: Status = "active",
    ends_in: timedelta = timedelta(days=30),
    product: str = "premium_monthly",
    auto_renews: bool = True,
    environment: Environment = "sandbox",
    account_id: str | None = None,
) -> StorePurchase:
    now = datetime.now(UTC)
    return StorePurchase(
        store_product_id=product,
        status=status,
        started_at=now - timedelta(days=1),
        current_period_end=now + ends_in,
        auto_renews=auto_renews,
        environment=environment,
        account_id=account_id,
    )


async def verify_play(
    api: Api,
    headers: dict[str, str],
    token: str = TOKEN,
    product_key: str = "monthly",
    key: str | None = None,
) -> Response:
    body = {"store": "google_play", "product_key": product_key, "purchase_token": token}
    return await api.client.post(VERIFY, json=body, headers=headers | {"Idempotency-Key": key or token})


async def premium_with_play(api: Api, email: str = "asha@example.com", token: str = TOKEN) -> dict[str, str]:
    headers = await signed_in(api, email)
    api.play.purchases[token] = store_says()
    assert (await verify_play(api, headers, token)).status_code == 200
    return headers


async def plan(api: Api, headers: dict[str, str]) -> str:
    me = (await api.client.get("/api/v1/me", headers=headers)).json()
    state = (await api.client.get(MINE, headers=headers)).json()
    assert me["plan"] == state["plan"]
    return str(state["plan"])


async def mine(api: Api, headers: dict[str, str]) -> dict[str, Any]:
    response = await api.client.get(MINE, headers=headers)
    assert response.status_code == 200
    body: dict[str, Any] = response.json()
    return body


def pubsub(message_id: str, **notification: Any) -> dict[str, Any]:
    """A Pub/Sub push as Google sends it."""
    data = {
        "version": "1.0",
        "packageName": FakePlayBilling.package_name,
        "eventTimeMillis": "1",
    } | notification
    message = {"data": base64.b64encode(json.dumps(data).encode()).decode(), "messageId": message_id}
    return {"message": message, "subscription": "projects/p/subscriptions/s"}


async def google_push(
    api: Api,
    message_id: str,
    notification_type: int,
    token: str = TOKEN,
    authorization: str = FakePlayBilling.genuine_push,
) -> Response:
    change = {
        "subscriptionNotification": {
            "version": "1.0",
            "notificationType": notification_type,
            "purchaseToken": token,
            "subscriptionId": "premium_monthly",
        }
    }
    return await api.client.post(
        GOOGLE_HOOK, json=pubsub(message_id, **change), headers={"Authorization": authorization}
    )


async def rows(api: Api) -> list[Subscription]:
    async with api.db() as session:
        return list(await session.scalars(select(Subscription)))


async def events(api: Api) -> list[SubscriptionEvent]:
    async with api.db() as session:
        return list(await session.scalars(select(SubscriptionEvent)))


# --- plans and the free plan ---


async def test_plans_list_the_products_with_the_stores_ids(store_api: Api) -> None:
    response = await store_api.client.get("/api/v1/subscriptions/plans")

    assert response.status_code == 200
    assert response.json() == [
        {
            "id": "premium",
            "products": [
                {
                    "key": "monthly",
                    "period": "month",
                    "play_product_id": "premium_monthly",
                    "app_store_product_id": "com.example.workoutiq.monthly",
                },
                {
                    "key": "yearly",
                    "period": "year",
                    "play_product_id": "premium_yearly",
                    "app_store_product_id": "com.example.workoutiq.yearly",
                },
            ],
        }
    ]


async def test_everyone_starts_on_the_free_plan(store_api: Api) -> None:
    headers = await signed_in(store_api)

    assert await mine(store_api, headers) == {
        "plan": "free",
        "status": None,
        "store": None,
        "product_key": None,
        "started_at": None,
        "renews_on": None,
        "access_until": None,
    }
    assert await plan(store_api, headers) == "free"


# --- verify ---


async def test_a_purchase_the_store_confirms_gives_premium(store_api: Api) -> None:
    headers = await signed_in(store_api)
    store_api.play.purchases[TOKEN] = bought = store_says()

    response = await verify_play(store_api, headers)

    assert response.status_code == 200
    body = response.json()
    assert (body["plan"], body["status"], body["store"], body["product_key"]) == (
        "premium",
        "active",
        "google_play",
        "monthly",
    )
    assert datetime.fromisoformat(body["renews_on"]) == bought.current_period_end
    assert body["access_until"] == body["renews_on"]
    assert await plan(store_api, headers) == "premium"
    [row] = await rows(store_api)
    # Only a hash of Google's token is kept.
    assert row.original_transaction_ref == hashlib.sha256(TOKEN.encode()).hexdigest()
    async with store_api.db() as session:
        stored = await session.scalar(text("SELECT row_to_json(s)::text FROM subscriptions s"))
    assert TOKEN not in str(stored)
    assert row.environment == "sandbox"


async def test_the_stores_product_counts_over_the_one_the_phone_names(store_api: Api) -> None:
    headers = await signed_in(store_api)
    store_api.play.purchases[TOKEN] = store_says()  # monthly, say after a downgrade in the store

    response = await verify_play(store_api, headers, product_key="yearly")

    assert (response.status_code, response.json()["product_key"]) == (200, "monthly")


@pytest.mark.parametrize(
    ("store_reports", "product_key"),
    [
        pytest.param(None, "monthly", id="unknown or pending token"),
        pytest.param(
            store_says(product="someone_elses_app_product"), "monthly", id="not one of our products"
        ),
    ],
)
async def test_a_purchase_the_store_does_not_confirm_gives_nothing(
    store_api: Api, store_reports: StorePurchase | None, product_key: str
) -> None:
    headers = await signed_in(store_api)
    if store_reports:
        store_api.play.purchases[TOKEN] = store_reports

    response = await verify_play(store_api, headers, product_key=product_key)

    assert (response.status_code, error_code(response)) == (422, "purchase_invalid")
    assert await plan(store_api, headers) == "free"
    assert await rows(store_api) == []


async def test_a_purchase_linked_to_another_account_is_409(store_api: Api) -> None:
    owner = await premium_with_play(store_api, "owner@example.com")
    other = await signed_in(store_api, "other@example.com")

    response = await verify_play(store_api, other, key="other-key")

    assert (response.status_code, error_code(response)) == (409, "purchase_linked_elsewhere")
    assert await plan(store_api, other) == "free"
    assert await plan(store_api, owner) == "premium"


async def test_verifying_the_same_purchase_again_keeps_one_row(store_api: Api) -> None:
    headers = await premium_with_play(store_api)

    again = await verify_play(store_api, headers, key="second-key")

    assert again.status_code == 200
    assert len(await rows(store_api)) == 1


async def test_verify_needs_an_idempotency_key_and_refuses_a_reused_one(store_api: Api) -> None:
    headers = await premium_with_play(store_api)
    body = {"store": "google_play", "product_key": "monthly", "purchase_token": TOKEN}

    without = await store_api.client.post(VERIFY, json=body, headers=headers)
    replay = await verify_play(store_api, headers)  # same key, same body
    reused = await verify_play(store_api, headers, token="another-token", key=TOKEN)

    assert without.status_code == 422
    assert replay.status_code == 200
    assert (reused.status_code, error_code(reused)) == (422, "idempotency_key_reused")


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"plan": "premium"}, id="plan"),
        pytest.param({"status": "active"}, id="status"),
        pytest.param({"current_period_end": "2099-01-01T00:00:00Z"}, id="period end"),
        pytest.param({"store": "app_store"}, id="a token sent as Apple's"),
    ],
)
async def test_the_phone_can_never_set_the_plan_itself(store_api: Api, body: dict[str, Any]) -> None:
    headers = await signed_in(store_api)
    request = {"store": "google_play", "product_key": "monthly", "purchase_token": TOKEN} | body

    response = await store_api.client.post(VERIFY, json=request, headers=headers | {"Idempotency-Key": "k"})
    profile = await store_api.client.patch("/api/v1/me/profile", json={"plan": "premium"}, headers=headers)

    assert (response.status_code, error_code(response)) == (422, "validation_failed")
    assert profile.status_code == 422
    assert await plan(store_api, headers) == "free"


async def test_a_store_that_cannot_be_reached_is_503_and_changes_nothing(store_api: Api) -> None:
    headers = await signed_in(store_api)
    store_api.play.down = True

    response = await verify_play(store_api, headers)

    assert (response.status_code, error_code(response)) == (503, "store_unavailable")
    assert response.headers["Retry-After"]
    assert await rows(store_api) == []


async def test_a_store_that_is_not_set_up_is_503(store_api: Api) -> None:
    headers = await signed_in(store_api)
    store_api.app.state.play_billing = None

    response = await verify_play(store_api, headers)

    assert (response.status_code, error_code(response)) == (503, "store_unavailable")


async def test_subscription_reads_need_sign_in(store_api: Api) -> None:
    response = await store_api.client.get(MINE)

    assert (response.status_code, error_code(response)) == (401, "unauthenticated")


# --- the state machine, driven by Google's notifications ---


async def test_purchase_then_cancel_keeps_access_to_the_period_end_then_expires(store_api: Api) -> None:
    headers = await premium_with_play(store_api)

    store_api.play.purchases[TOKEN] = store_says("cancelled", auto_renews=False)
    assert (await google_push(store_api, "m1", CANCELED)).status_code == 204
    cancelled = await mine(store_api, headers)

    store_api.play.purchases[TOKEN] = store_says("expired", ends_in=-timedelta(minutes=1), auto_renews=False)
    assert (await google_push(store_api, "m2", EXPIRED)).status_code == 204
    expired = await mine(store_api, headers)

    assert (cancelled["plan"], cancelled["status"], cancelled["renews_on"]) == ("premium", "cancelled", None)
    assert cancelled["access_until"] is not None
    assert (expired["plan"], expired["status"], expired["access_until"]) == ("free", "expired", None)


async def test_a_cancelled_subscription_ends_with_its_period_even_without_a_notification(
    store_api: Api,
) -> None:
    headers = await premium_with_play(store_api)
    store_api.play.purchases[TOKEN] = store_says("cancelled", auto_renews=False)
    await google_push(store_api, "m1", CANCELED)

    async with store_api.db() as session:
        await session.execute(
            update(Subscription).values(current_period_end=func.now() - timedelta(seconds=1))
        )
        await session.commit()

    assert await plan(store_api, headers) == "free"


@pytest.mark.parametrize(
    ("status", "notification_type", "premium"),
    [("in_grace", IN_GRACE, "premium"), ("on_hold", ON_HOLD, "free")],
)
async def test_grace_keeps_premium_and_on_hold_does_not(
    store_api: Api, status: Status, notification_type: int, premium: str
) -> None:
    headers = await premium_with_play(store_api)
    store_api.play.purchases[TOKEN] = store_says(status)

    await google_push(store_api, "m1", notification_type)

    assert (await mine(store_api, headers))["status"] == status
    assert await plan(store_api, headers) == premium


async def voided_push(api: Api, message_id: str) -> Response:
    voided = {"voidedPurchaseNotification": {"purchaseToken": TOKEN, "orderId": "GPA.1", "productType": 1}}
    return await api.client.post(
        GOOGLE_HOOK,
        json=pubsub(message_id, **voided),
        headers={"Authorization": FakePlayBilling.genuine_push},
    )


async def test_a_refund_that_leaves_no_access_ends_premium_and_stays_final(store_api: Api) -> None:
    headers = await premium_with_play(store_api)
    paid = store_api.play.purchases[TOKEN]
    store_api.play.purchases[TOKEN] = store_says("expired", ends_in=-timedelta(minutes=1))

    response = await voided_push(store_api, "m1")
    refunded = await mine(store_api, headers)
    # Google then reports the token as a cancelled subscription of the same period: no newer paid period.
    store_api.play.purchases[TOKEN] = replace(paid, status="cancelled", auto_renews=False)
    await google_push(store_api, "m2", CANCELED)

    assert response.status_code == 204
    assert (refunded["plan"], refunded["status"]) == ("free", "refunded")
    assert ((await mine(store_api, headers))["status"], await plan(store_api, headers)) == (
        "refunded",
        "free",
    )


async def test_a_refund_of_an_older_renewal_keeps_the_paid_period(store_api: Api) -> None:
    headers = await premium_with_play(store_api)  # the store still grants the current period

    await voided_push(store_api, "m1")

    assert ((await mine(store_api, headers))["status"], await plan(store_api, headers)) == (
        "active",
        "premium",
    )


async def test_a_revoked_subscription_ends_premium_at_once(store_api: Api) -> None:
    headers = await premium_with_play(store_api)

    await google_push(store_api, "m1", REVOKED)  # the store still says active: the notification wins

    assert ((await mine(store_api, headers))["status"], await plan(store_api, headers)) == ("revoked", "free")


async def test_after_a_revocation_only_a_new_purchase_gives_premium_again(store_api: Api) -> None:
    headers = await premium_with_play(store_api)
    await google_push(store_api, "m1", REVOKED)

    await google_push(store_api, "m2", PURCHASED)  # the old token: stays revoked
    after_push = await plan(store_api, headers)
    store_api.play.purchases["new-token"] = store_says()
    await verify_play(store_api, headers, token="new-token")  # a resubscription is a new token

    assert after_push == "free"
    assert await plan(store_api, headers) == "premium"


async def test_a_repeated_notification_is_applied_once(store_api: Api) -> None:
    headers = await premium_with_play(store_api)
    store_api.play.purchases[TOKEN] = store_says("cancelled", auto_renews=False)
    first = await google_push(store_api, "m1", CANCELED)

    store_api.play.purchases[TOKEN] = store_says("expired", ends_in=-timedelta(minutes=1))
    repeat = await google_push(store_api, "m1", CANCELED)

    assert first.status_code == repeat.status_code == 204
    assert (await mine(store_api, headers))["status"] == "cancelled"
    [event] = await events(store_api)
    assert (event.event_type, event.payload, event.processed_at is not None) == (
        "subscription",
        {"notification_type": CANCELED},
        True,
    )


@pytest.mark.parametrize("authorization", ["Bearer forged-token", "", "Basic abc"])
async def test_a_forged_google_notification_is_401_and_changes_nothing(
    store_api: Api, authorization: str
) -> None:
    headers = await premium_with_play(store_api)
    store_api.play.purchases[TOKEN] = store_says("expired", ends_in=-timedelta(minutes=1))

    response = await google_push(store_api, "m1", EXPIRED, authorization=authorization)

    assert (response.status_code, error_code(response)) == (401, "unauthenticated")
    assert await plan(store_api, headers) == "premium"
    assert await events(store_api) == []


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(base64.b64encode(b"not json").decode(), id="not json"),
        pytest.param("%%%", id="not base64"),
        pytest.param(
            base64.b64encode(
                json.dumps({"packageName": "com.other.app", "testNotification": {}}).encode()
            ).decode(),
            id="another app",
        ),
    ],
)
async def test_a_genuine_push_that_is_not_ours_is_acknowledged_and_ignored(store_api: Api, data: str) -> None:
    body = {"message": {"data": data, "messageId": "m1"}}

    response = await store_api.client.post(
        GOOGLE_HOOK, json=body, headers={"Authorization": FakePlayBilling.genuine_push}
    )

    assert response.status_code == 204
    assert await events(store_api) == []


async def test_a_notification_about_an_unlinked_purchase_is_kept_unapplied(store_api: Api) -> None:
    response = await google_push(store_api, "m1", PURCHASED, token="nobody-verified-this")

    assert response.status_code == 204
    [event] = await events(store_api)
    assert (event.subscription_id, event.processed_at) == (None, None)
    assert "nobody-verified-this" not in json.dumps(event.payload)


async def test_a_google_notification_while_the_store_is_down_is_retried_later(store_api: Api) -> None:
    headers = await premium_with_play(store_api)
    store_api.play.down = True

    refused = await google_push(store_api, "m1", CANCELED)
    store_api.play.down = False
    store_api.play.purchases[TOKEN] = store_says("cancelled", auto_renews=False)
    retried = await google_push(store_api, "m1", CANCELED)

    assert refused.status_code == 503  # Pub/Sub sends it again
    assert retried.status_code == 204
    assert (await mine(store_api, headers))["status"] == "cancelled"


# --- the App Store ---


def apple_notice(
    notification_type: str, notice_id: str = "n1", original_id: str = "2000001"
) -> AppStoreNotice:
    return AppStoreNotice(
        notification_id=notice_id,
        notification_type=notification_type,
        subtype=None,
        original_transaction_id=original_id,
        environment="sandbox",
    )


async def premium_with_apple(api: Api) -> dict[str, str]:
    headers = await signed_in(api)
    api.app_store.transactions["signed-tx"] = "2000001"
    api.app_store.purchases["2000001"] = store_says(product="com.example.workoutiq.yearly")
    body = {"store": "app_store", "product_key": "yearly", "signed_transaction": "signed-tx"}
    response = await api.client.post(VERIFY, json=body, headers=headers | {"Idempotency-Key": "apple-1"})
    assert response.status_code == 200, response.text
    return headers


async def test_an_app_store_purchase_gives_premium(store_api: Api) -> None:
    headers = await premium_with_apple(store_api)

    state = await mine(store_api, headers)

    assert (state["plan"], state["store"], state["product_key"]) == ("premium", "app_store", "yearly")
    [row] = await rows(store_api)
    assert row.original_transaction_ref == "2000001"


async def test_apple_notifications_drive_the_state_and_repeats_are_ignored(store_api: Api) -> None:
    headers = await premium_with_apple(store_api)
    store_api.app_store.notices["p1"] = apple_notice("DID_CHANGE_RENEWAL_STATUS")
    store_api.app_store.purchases["2000001"] = store_says(
        "cancelled", product="com.example.workoutiq.yearly", auto_renews=False
    )
    store_api.app_store.notices["p2"] = apple_notice("REFUND", notice_id="n2")

    first = await store_api.client.post(APPLE_HOOK, json={"signedPayload": "p1"})
    cancelled = await mine(store_api, headers)
    store_api.app_store.purchases["2000001"] = store_says("revoked", product="com.example.workoutiq.yearly")
    refund = await store_api.client.post(APPLE_HOOK, json={"signedPayload": "p2"})
    store_api.app_store.purchases["2000001"] = store_says(product="com.example.workoutiq.yearly")
    repeat = await store_api.client.post(APPLE_HOOK, json={"signedPayload": "p1"})

    assert first.status_code == refund.status_code == repeat.status_code == 200
    assert (cancelled["plan"], cancelled["status"]) == ("premium", "cancelled")
    assert ((await mine(store_api, headers))["status"], await plan(store_api, headers)) == (
        "refunded",
        "free",
    )
    assert len(await events(store_api)) == 2


async def test_a_forged_apple_notification_is_401_and_changes_nothing(store_api: Api) -> None:
    headers = await premium_with_apple(store_api)

    response = await store_api.client.post(APPLE_HOOK, json={"signedPayload": "forged"})

    assert (response.status_code, error_code(response)) == (401, "unauthenticated")
    assert await plan(store_api, headers) == "premium"
    assert await events(store_api) == []


# --- restore ---


async def test_restore_links_what_the_store_confirms(store_api: Api) -> None:
    headers = await signed_in(store_api)
    store_api.play.purchases[TOKEN] = store_says()
    body = {"store": "google_play", "purchase_tokens": ["unknown-token", TOKEN]}

    response = await store_api.client.post(RESTORE, json=body, headers=headers)

    assert response.status_code == 200
    assert response.json()["plan"] == "premium"


async def test_restore_with_nothing_confirmed_is_null(store_api: Api) -> None:
    headers = await signed_in(store_api)
    body = {"store": "app_store", "signed_transactions": ["not-a-purchase"]}

    response = await store_api.client.post(RESTORE, json=body, headers=headers)

    assert (response.status_code, response.json()) == (200, None)


async def test_restoring_another_accounts_purchase_is_409(store_api: Api) -> None:
    await premium_with_play(store_api, "owner@example.com")
    other = await signed_in(store_api, "other@example.com")
    body = {"store": "google_play", "purchase_tokens": [TOKEN]}

    response = await store_api.client.post(RESTORE, json=body, headers=other)

    assert (response.status_code, error_code(response)) == (409, "purchase_linked_elsewhere")


# --- every Premium check follows the subscription ---


async def test_require_premium_on_the_coach_flips_with_the_status(store_api: Api) -> None:
    headers = await signed_in(store_api)
    question = {"message": "How many sets should I do for chest each week?"}

    free = await coach_chat(store_api.client, headers, key="c1", **question)
    store_api.play.purchases[TOKEN] = store_says()
    await verify_play(store_api, headers)
    premium = await coach_chat(store_api.client, headers, key="c2", **question)
    await google_push(store_api, "m1", REVOKED)
    revoked = await coach_chat(store_api.client, headers, key="c3", **question)

    assert (free.status_code, error_code(free)) == (403, "premium_required")
    assert premium.status_code == 200
    assert (revoked.status_code, error_code(revoked)) == (403, "premium_required")


async def test_premium_programs_and_progress_follow_the_subscription(store_api: Api) -> None:
    await plan_limits_on(store_api)
    headers = await signed_in(store_api)

    async def reads() -> list[int]:
        program = await store_api.client.get("/api/v1/programs/ppl_6day", headers=headers)
        year = await store_api.client.get("/api/v1/progress?range=year", headers=headers)
        return [program.status_code, year.status_code]

    before = await reads()
    store_api.play.purchases[TOKEN] = store_says()
    await verify_play(store_api, headers)
    during = await reads()
    store_api.play.purchases[TOKEN] = store_says("expired", ends_in=-timedelta(minutes=1))
    await google_push(store_api, "m1", EXPIRED)

    assert before == [403, 403]
    assert during == [200, 200]
    assert await reads() == [403, 403]


# --- the hourly reconcile ---


def reconcile_ctx(api: Api) -> dict[str, Any]:
    """The worker's ctx as the job reads it."""
    return {
        "sessionmaker": api.app.state.sessionmaker,
        "configuration": api.app.state.configuration,
        "play_billing": api.play,
        "app_store": api.app_store,
    }


async def test_reconcile_rechecks_app_store_rows_and_expires_lapsed_google_rows(store_api: Api) -> None:
    apple = await premium_with_apple(store_api)
    google = await premium_with_play(store_api, "other@example.com")
    async with store_api.db() as session:
        long_ago = func.now() - timedelta(hours=2)
        await session.execute(update(Subscription).values(last_verified_at=long_ago))
        await session.execute(
            update(Subscription)
            .where(Subscription.store == "app_store")
            .values(current_period_end=func.now() + timedelta(hours=1))
        )
        await session.execute(
            update(Subscription)
            .where(Subscription.store == "google_play")
            .values(current_period_end=func.now() - timedelta(days=2))
        )
        await session.commit()
    store_api.app_store.purchases["2000001"] = store_says("expired", ends_in=-timedelta(minutes=1))
    await reconcile_subscriptions(reconcile_ctx(store_api))  # the arq job, as the hourly cron runs it

    assert ((await mine(store_api, apple))["status"], await plan(store_api, apple)) == ("expired", "free")
    assert (await mine(store_api, google))["status"] == "expired"


async def test_reconcile_stops_while_the_app_store_is_down(store_api: Api) -> None:
    headers = await premium_with_apple(store_api)
    async with store_api.db() as session:
        await session.execute(
            update(Subscription).values(
                last_verified_at=func.now() - timedelta(hours=2),
                current_period_end=func.now() + timedelta(hours=1),
            )
        )
        await session.commit()
    store_api.app_store.down = True

    await reconcile_subscriptions(reconcile_ctx(store_api))

    assert (await mine(store_api, headers))["status"] == "active"


# --- privacy ---


async def test_no_purchase_token_reaches_the_logs(store_api: Api, capsys: pytest.CaptureFixture[str]) -> None:
    await premium_with_play(store_api)
    store_api.play.purchases[TOKEN] = store_says("cancelled", auto_renews=False)
    await google_push(store_api, "m1", CANCELED)

    output = capsys.readouterr()

    assert "store_notification" in output.out + output.err
    assert TOKEN not in output.out + output.err


# --- fix round 1: the live server's sandbox rule, the account on the purchase, races and limits ---


async def test_on_the_live_server_sandbox_purchases_give_premium_only_to_listed_accounts(
    store_api: Api,
) -> None:
    tester = await premium_with_play(store_api)  # a sandbox (test) purchase
    store_api.play.purchases["real-token"] = store_says(environment="production")
    buyer = await signed_in(store_api, "buyer@example.com")
    await verify_play(store_api, buyer, token="real-token")
    store_api.app.state.configuration.live = True  # ENV=prod

    not_listed = (await plan(store_api, tester), await plan(store_api, buyer))
    await save_config(store_api, ConfigKey.SANDBOX_PURCHASE_ACCOUNTS, [await my_id(store_api, tester)])

    assert not_listed == ("free", "premium")
    assert await plan(store_api, tester) == "premium"


@pytest.mark.parametrize(
    ("account", "status"),
    [("this one", 200), ("none", 200), ("another", 409), ("not a user id", 409)],
)
async def test_a_purchase_made_for_another_account_is_409(store_api: Api, account: str, status: int) -> None:
    headers = await signed_in(store_api)
    account_ids = {
        "this one": await my_id(store_api, headers),
        "none": None,
        "another": str(uuid.uuid4()),
        "not a user id": "someone",
    }
    store_api.play.purchases[TOKEN] = store_says(account_id=account_ids[account])

    response = await verify_play(store_api, headers)

    assert response.status_code == status
    assert len(await rows(store_api)) == (1 if status == 200 else 0)


async def test_a_revocation_that_arrives_while_verify_asks_the_store_still_applies(store_api: Api) -> None:
    headers = await signed_in(store_api)
    store_api.play.purchases[TOKEN] = store_says()
    ask_the_store = store_api.play.fetch
    revocations: list[Response] = []

    async def revoked_meanwhile(token: str) -> StorePurchase | None:
        revocations.append(await google_push(store_api, "m1", REVOKED))  # lands before the row exists
        return await ask_the_store(token)

    store_api.play.fetch = revoked_meanwhile  # type: ignore[method-assign, assignment]
    response = await verify_play(store_api, headers)

    assert [r.status_code for r in revocations] == [204]
    assert (response.status_code, response.json()["status"], response.json()["plan"]) == (
        200,
        "revoked",
        "free",
    )
    [event] = await events(store_api)
    assert event.processed_at is not None


async def test_two_restores_with_crossed_purchases_both_succeed(store_api: Api) -> None:
    headers = await signed_in(store_api)
    for token in ("t1", "t2"):
        store_api.play.purchases[token] = store_says()

    async def restore(tokens: list[str]) -> Response:
        body = {"store": "google_play", "purchase_tokens": tokens}
        return await store_api.client.post(RESTORE, json=body, headers=headers)

    first, second = await asyncio.gather(restore(["t1", "t2"]), restore(["t2", "t1"]))

    assert (first.status_code, second.status_code) == (200, 200)
    assert len(await rows(store_api)) == 2


async def test_restore_counts_each_purchase_sent_against_the_hourly_checks(store_api: Api) -> None:
    headers = await signed_in(store_api)
    user_id = await my_id(store_api, headers)
    for _check in range(25):
        await rate_limit.retry_after(store_api.app.state.redis, f"purchases:{user_id}", 30, 3600)

    def body(count: int) -> dict[str, Any]:
        # A repeated token is sent once to the store, and counted once.
        return {"store": "google_play", "purchase_tokens": [f"t{n}" for n in range(count)] + ["t0"]}

    six = await store_api.client.post(RESTORE, json=body(6), headers=headers)
    five = await store_api.client.post(RESTORE, json=body(5), headers=headers)

    assert (six.status_code, error_code(six)) == (429, "rate_limited")
    assert (five.status_code, five.json()) == (200, None)


async def test_only_refused_webhook_calls_count_against_an_address(store_api: Api) -> None:
    await premium_with_play(store_api)
    forged = [
        await google_push(store_api, f"f{n}", PURCHASED, authorization="Bearer forged") for n in range(59)
    ]
    genuine = [await google_push(store_api, f"g{n}", PURCHASED) for n in range(5)]
    last_allowed = await google_push(store_api, "f59", PURCHASED, authorization="Bearer forged")

    blocked = await google_push(store_api, "f60", PURCHASED, authorization="Bearer forged")
    still_genuine = await google_push(store_api, "g9", PURCHASED)
    store_api.app_store.notices["p1"] = apple_notice("DID_RENEW")
    apple = await store_api.client.post(APPLE_HOOK, json={"signedPayload": "p1"})

    assert {r.status_code for r in forged} == {401}
    assert {r.status_code for r in genuine} == {204}
    assert last_allowed.status_code == 401
    assert (blocked.status_code, error_code(blocked)) == (429, "rate_limited")
    # Google's shared addresses: a genuine push is never refused. Apple's hook refuses before checking, even a
    # genuine notification (Apple sends from its own addresses).
    assert still_genuine.status_code == 204
    assert (apple.status_code, error_code(apple)) == (429, "rate_limited")


async def test_an_app_store_refund_is_undone_only_by_a_newer_paid_period(store_api: Api) -> None:
    headers = await premium_with_apple(store_api)  # paid for 30 days
    yearly = "com.example.workoutiq.yearly"
    store_api.app_store.purchases["2000001"] = store_says("revoked", product=yearly)
    store_api.app_store.notices["p1"] = apple_notice("REFUND")
    await store_api.client.post(APPLE_HOOK, json={"signedPayload": "p1"})
    store_api.app_store.notices["p2"] = apple_notice("DID_CHANGE_RENEWAL_STATUS", notice_id="n2")
    store_api.app_store.notices["p3"] = apple_notice("SUBSCRIBED", notice_id="n3")

    store_api.app_store.purchases["2000001"] = store_says(product=yearly, ends_in=timedelta(days=29))
    await store_api.client.post(APPLE_HOOK, json={"signedPayload": "p2"})  # an older answer
    stale = await plan(store_api, headers)
    store_api.app_store.purchases["2000001"] = store_says(product=yearly, ends_in=timedelta(days=60))
    await store_api.client.post(APPLE_HOOK, json={"signedPayload": "p3"})  # subscribed again

    assert stale == "free"
    assert ((await mine(store_api, headers))["status"], await plan(store_api, headers)) == (
        "active",
        "premium",
    )


async def test_the_lapse_sweep_leaves_google_on_hold_alone(store_api: Api) -> None:
    headers = await premium_with_play(store_api)
    store_api.play.purchases[TOKEN] = store_says("on_hold", ends_in=-timedelta(days=2))
    await google_push(store_api, "m1", ON_HOLD)

    await reconcile_subscriptions(reconcile_ctx(store_api))

    assert (await mine(store_api, headers))["status"] == "on_hold"


async def test_the_subscription_says_when_it_started(store_api: Api) -> None:
    headers = await premium_with_play(store_api)

    state = await mine(store_api, headers)

    assert state["started_at"] is not None


# --- fix round 2: older store answers never overwrite newer ones; a paused refund; a refund during verify ---


async def test_a_renewal_applied_while_verify_asks_the_store_is_kept(store_api: Api) -> None:
    headers = await premium_with_play(store_api)  # paid for 30 days
    ask_the_store = store_api.play.fetch
    calls = 0

    async def renewed_meanwhile(token: str) -> StorePurchase | None:
        nonlocal calls
        calls += 1
        answer = await ask_the_store(token)  # verify's answer: the 30-day period
        if calls == 1:
            store_api.play.purchases[TOKEN] = store_says(ends_in=timedelta(days=60))
            await google_push(store_api, "m1", RENEWED)
        return answer

    store_api.play.fetch = renewed_meanwhile  # type: ignore[method-assign, assignment]
    before = await mine(store_api, headers)
    response = await verify_play(store_api, headers, key="second-check")

    assert response.status_code == 200
    assert response.json()["access_until"] > before["access_until"]


async def test_a_refund_applied_while_verify_asks_the_store_is_kept(store_api: Api) -> None:
    headers = await premium_with_play(store_api)  # paid for 30 days
    ask_the_store = store_api.play.fetch
    calls = 0

    async def refunded_meanwhile(token: str) -> StorePurchase | None:
        nonlocal calls
        calls += 1
        if calls == 1:  # verify's answer: renewed for 60 days; then that renewal is refunded
            store_api.play.purchases[TOKEN] = store_says(ends_in=timedelta(days=60))
            answer = await ask_the_store(token)
            store_api.play.purchases[TOKEN] = store_says("expired", ends_in=-timedelta(minutes=1))
            await voided_push(store_api, "m1")
            return answer
        return await ask_the_store(token)

    store_api.play.fetch = refunded_meanwhile  # type: ignore[method-assign, assignment]
    response = await verify_play(store_api, headers, key="second-check")

    assert (response.json()["status"], response.json()["plan"]) == ("refunded", "free")


async def test_reconcile_keeps_a_notification_applied_while_it_asks_the_store(store_api: Api) -> None:
    headers = await premium_with_apple(store_api)
    async with store_api.db() as session:
        await session.execute(
            update(Subscription).values(
                last_verified_at=func.now() - timedelta(hours=2),
                current_period_end=func.now() + timedelta(hours=1),
            )
        )
        await session.commit()
    yearly = "com.example.workoutiq.yearly"
    expired = store_says("expired", product=yearly, ends_in=-timedelta(minutes=1))
    store_api.app_store.purchases["2000001"] = expired
    store_api.app_store.notices["p1"] = apple_notice("DID_RENEW")
    ask_the_store = store_api.app_store.fetch
    calls = 0

    async def renewed_meanwhile(ref: str, environment: Environment) -> StorePurchase | None:
        nonlocal calls
        calls += 1
        answer = await ask_the_store(ref, environment)  # reconcile's answer: expired
        if calls == 1:
            store_api.app_store.purchases["2000001"] = store_says(product=yearly)
            await store_api.client.post(APPLE_HOOK, json={"signedPayload": "p1"})
        return answer

    store_api.app_store.fetch = renewed_meanwhile  # type: ignore[method-assign, assignment]
    await reconcile_subscriptions(reconcile_ctx(store_api))

    state = await mine(store_api, headers)
    assert (state["status"], await plan(store_api, headers)) == ("active", "premium")


async def test_a_google_refund_while_paused_ends_when_the_subscription_is_paid_again(store_api: Api) -> None:
    headers = await premium_with_play(store_api)
    store_api.play.purchases[TOKEN] = store_says("on_hold", ends_in=-timedelta(days=1))
    await google_push(store_api, "m1", ON_HOLD)
    await voided_push(store_api, "m2")  # last month's order refunded while paused: no access now
    refunded = await mine(store_api, headers)

    store_api.play.purchases[TOKEN] = store_says()  # resumed and paid for a new period
    await google_push(store_api, "m3", RECOVERED)

    assert refunded["status"] == "refunded"
    state = await mine(store_api, headers)
    assert (state["status"], await plan(store_api, headers)) == ("active", "premium")


async def test_a_refund_that_arrives_while_verify_asks_the_store_is_asked_about_again(store_api: Api) -> None:
    headers = await signed_in(store_api)
    store_api.play.purchases[TOKEN] = store_says()
    ask_the_store = store_api.play.fetch
    calls = 0

    async def refunded_meanwhile(token: str) -> StorePurchase | None:
        nonlocal calls
        calls += 1
        answer = await ask_the_store(token)  # the first answer: active, from before the refund
        if calls == 1:
            store_api.play.purchases[TOKEN] = store_says("expired", ends_in=-timedelta(minutes=1))
            await voided_push(store_api, "m1")  # lands before the row exists
        return answer

    store_api.play.fetch = refunded_meanwhile  # type: ignore[method-assign, assignment]
    response = await verify_play(store_api, headers)

    assert calls == 3  # verify, the refund push's own check, verify again
    assert (response.status_code, response.json()["plan"]) == (200, "free")


# --- fix round 3: Apple's REFUND_REVERSED; a refund for a purchase linked meanwhile ---


async def test_an_apple_refund_reversed_gives_premium_back_but_a_revocation_stays(store_api: Api) -> None:
    headers = await premium_with_apple(store_api)
    paid = store_api.app_store.purchases["2000001"]
    store_api.app_store.purchases["2000001"] = replace(paid, status="revoked")
    store_api.app_store.notices["p1"] = apple_notice("REFUND")
    await store_api.client.post(APPLE_HOOK, json={"signedPayload": "p1"})
    refunded = await mine(store_api, headers)

    store_api.app_store.purchases["2000001"] = paid  # Apple reversed the refund: the same paid period
    store_api.app_store.notices["p2"] = apple_notice("REFUND_REVERSED", notice_id="n2")
    await store_api.client.post(APPLE_HOOK, json={"signedPayload": "p2"})
    reversed_state = await mine(store_api, headers)
    store_api.app_store.notices["p3"] = apple_notice("REVOKE", notice_id="n3")
    await store_api.client.post(APPLE_HOOK, json={"signedPayload": "p3"})
    store_api.app_store.notices["p4"] = apple_notice("REFUND_REVERSED", notice_id="n4")
    await store_api.client.post(APPLE_HOOK, json={"signedPayload": "p4"})

    assert refunded["status"] == "refunded"
    assert (reversed_state["status"], reversed_state["plan"]) == ("active", "premium")
    assert ((await mine(store_api, headers))["status"], await plan(store_api, headers)) == ("revoked", "free")


async def test_a_refund_for_a_purchase_linked_meanwhile_asks_the_store(store_api: Api) -> None:
    """The refund arrives before any account has linked the token; a verify links it before the refund is
    recorded. The store still grants the current period (an older renewal was refunded): Premium stays."""
    headers = await signed_in(store_api)
    store_api.play.purchases[TOKEN] = store_says()
    ask_the_store = store_api.play.fetch
    calls = 0

    async def linked_meanwhile(token: str) -> StorePurchase | None:
        nonlocal calls
        calls += 1
        if calls == 1:  # the refund push's store call: a verify links the purchase first
            assert (await verify_play(store_api, headers)).status_code == 200
        return await ask_the_store(token)

    store_api.play.fetch = linked_meanwhile  # type: ignore[method-assign, assignment]
    await voided_push(store_api, "m1")

    assert ((await mine(store_api, headers))["status"], await plan(store_api, headers)) == (
        "active",
        "premium",
    )
