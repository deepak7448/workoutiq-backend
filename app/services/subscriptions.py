"""Subscriptions (API.md §15, DATA_MODEL §13): Premium only from what a store's server confirms (spec §26, "do
not simulate successful payments").

The entitlement state machine: every change arrives from a store (verify, restore, a notification, the hourly
reconcile) and goes through `apply`, or `end_access` for a refund or revocation. Access = a status in
ACCESS_STATUSES with the period not ended, so a cancelled subscription keeps Premium until its end, and
on-hold, expired, refunded and revoked give none.

No database transaction (or connection) is held while a store is asked: reads end with a commit first, and
writes to one purchase happen under its lock (`repo.lock_ref`) after the store has answered. Each answer
carries the database time the store was asked (`asked_at`); a row already holding a later answer keeps it
(`last_verified_at` is that time), so a slow call never puts back an older state.
"""

import base64
import hashlib
import uuid
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import structlog
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.app_store import AppStore
from app.clients.play_billing import PlayBilling
from app.clients.stores import Environment, NotificationRefused, StorePurchase, StoreUnavailable
from app.core.errors import OUTAGE_RETRY_AFTER_S, AppError
from app.core.messages import ErrorCode
from app.models.billing import ACCESS_STATUSES, SubscriptionEvent, SubscriptionProduct
from app.models.billing import Subscription as SubscriptionRow
from app.repositories import subscriptions as repo
from app.schemas.subscriptions import (
    AppStoreNotification,
    PlayDeveloperNotification,
    PubSubPush,
    PurchaseProof,
    RestoreRequest,
    Store,
    StoreProduct,
    Subscription,
    SubscriptionPlan,
)
from app.services.meta import MetaService

log = structlog.get_logger()

# Google's notification and product type numbers (Real-time developer notifications).
PLAY_REVOKED = 12  # SUBSCRIPTION_REVOKED: access ends at once
PLAY_SUBSCRIPTION_PRODUCT = 1  # a voided purchase's productType for a subscription
# Our event types (subscription_events.event_type). Google's: "subscription", "subscription_revoked",
# "voided_purchase", "other"; Apple's: its notificationType.
ENDS_AT_ONCE = frozenset({"subscription_revoked", "REVOKE"})
REFUNDS = frozenset({"voided_purchase", "REFUND"})  # end access only if the store no longer grants it
REFUND_REVERSED = "REFUND_REVERSED"  # Apple took a refund back: the store's answer applies again
ENDED_BY_STORE = ("refunded", "revoked")
# Reconcile (ARCHITECTURE §10): App Store rows whose period ends within a day or ended in the last 60 days
# (Apple retries billing for up to 60 days), not checked in the last hour, a batch at a time.
RECHECK_AHEAD = timedelta(days=1)
RECHECK_BEHIND = timedelta(days=60)
RECHECK_EVERY = timedelta(hours=1)
RECHECK_BATCH = 50
# A Google row past its period by this long with no notification is labelled expired (its access ended).
LAPSED_AFTER = timedelta(days=1)


@dataclass(frozen=True)
class Confirmed:
    """A purchase the store's server confirmed, of one of our products."""

    ref: str  # subscriptions.original_transaction_ref
    purchase: StorePurchase
    product: SubscriptionProduct
    asked_at: datetime


@dataclass(frozen=True)
class Answer:
    """What a store's server said about a purchase after a notification (None: it doesn't know it)."""

    purchase: StorePurchase | None
    asked_at: datetime


def token_ref(purchase_token: str) -> str:
    """Only this hash of a Play purchase token is stored: the token itself lets anyone query the purchase."""
    return hashlib.sha256(purchase_token.encode()).hexdigest()


def grants_access(purchase: StorePurchase | None) -> bool:
    return (
        purchase is not None
        and purchase.status in ACCESS_STATUSES
        and purchase.current_period_end > datetime.now(UTC)
    )


def store_product_id(product: SubscriptionProduct, store: str) -> str | None:
    return product.play_product_id if store == "google_play" else product.app_store_product_id


def names_another_account(account_id: str | None, user_id: uuid.UUID) -> bool:
    """The phone puts our user id on the purchase (appAccountToken / obfuscatedExternalAccountId); one that
    names someone else (or isn't a user id) is that person's purchase. None: the first account to verify it
    keeps it."""
    if account_id is None:
        return False
    try:
        return uuid.UUID(account_id) != user_id
    except ValueError:
        return True


def state_of(found: tuple[SubscriptionRow, bool] | None) -> Subscription:
    if found is None:
        return Subscription(
            plan="free",
            status=None,
            store=None,
            product_key=None,
            started_at=None,
            renews_on=None,
            access_until=None,
        )
    row, access = found
    return Subscription(
        plan="premium" if access else "free",
        status=row.status,
        store=row.store,
        product_key=row.product.key,
        started_at=row.started_at,
        renews_on=row.current_period_end if access and row.auto_renews else None,
        access_until=row.current_period_end if access else None,
    )


async def store_plans(session: AsyncSession) -> list[SubscriptionPlan]:
    """The Premium plan with its active store products (none before the stores are set up)."""
    products = await repo.active_products(session)
    if not products:
        return []
    return [SubscriptionPlan(id="premium", products=[StoreProduct.model_validate(p) for p in products])]


def store_unavailable() -> AppError:
    return AppError(ErrorCode.STORE_UNAVAILABLE, headers={"Retry-After": str(OUTAGE_RETRY_AFTER_S)})


async def from_store[T](call: Awaitable[T]) -> T:
    """A store call; its failures become API errors."""
    try:
        return await call
    except StoreUnavailable:
        raise store_unavailable() from None
    except NotificationRefused:
        raise AppError(ErrorCode.UNAUTHENTICATED) from None


class SubscriptionsService:
    def __init__(
        self,
        session: AsyncSession,
        meta: MetaService,
        play: PlayBilling | None,
        app_store: AppStore | None,
    ) -> None:
        self.session = session
        self.meta = meta
        self.play = play
        self.app_store = app_store

    # --- the phone ---

    async def plans(self) -> list[SubscriptionPlan]:
        return await store_plans(self.session)

    async def state(self, user_id: uuid.UUID) -> Subscription:
        sandbox_counts = await self.meta.sandbox_purchases_count_for(user_id)
        return state_of(await repo.current(self.session, user_id, sandbox_counts))

    async def verify(self, user_id: uuid.UUID, body: PurchaseProof) -> Subscription:
        proof = body.proof()
        products = await self.products(body.store)
        confirmed = await self.latest(body.store, proof, products)
        if confirmed is None:
            raise AppError(ErrorCode.PURCHASE_INVALID)
        if not await self.link(user_id, body.store, confirmed):
            raise AppError(ErrorCode.PURCHASE_LINKED_ELSEWHERE)
        await self.session.commit()
        return await self.state(user_id)

    async def restore(self, user_id: uuid.UUID, body: RestoreRequest) -> Subscription | None:
        """Links every purchase the store confirms. None when it confirms none; 409 when the only ones it
        confirms belong to other accounts."""
        proofs = body.proofs()
        products = await self.products(body.store)
        found: dict[str, Confirmed] = {}
        for proof in proofs:
            if confirmed := await self.latest(body.store, proof, products):
                found[confirmed.ref] = confirmed  # two transactions of one subscription: one row
        linked = elsewhere = False
        for ref in sorted(found):  # one lock order for everyone, so two restores never deadlock
            if await self.link(user_id, body.store, found[ref]):
                linked = True
            else:
                elsewhere = True
        if not linked:
            if elsewhere:
                raise AppError(ErrorCode.PURCHASE_LINKED_ELSEWHERE)
            return None
        await self.session.commit()
        return await self.state(user_id)

    async def end_reads(self) -> datetime:
        """Ends the read transaction before a store call (the connection goes back to the pool) and returns
        the time the store is asked from, by the database's clock (the one `received_at` uses)."""
        asked_at = await repo.clock(self.session)
        await self.session.commit()
        return asked_at

    async def latest(
        self, store: Store, proof: str, products: dict[str, SubscriptionProduct]
    ) -> Confirmed | None:
        """The store's answer, asked once more when a refund notification about the purchase arrived while
        it was being asked (no row to apply it to yet): the first answer may predate the refund."""
        confirmed = await self.confirmed(store, proof, products)
        if confirmed and await repo.unapplied_events(
            self.session, store, confirmed.ref, REFUNDS, confirmed.asked_at
        ):
            return await self.confirmed(store, proof, products)
        return confirmed

    async def confirmed(
        self, store: Store, proof: str, products: dict[str, SubscriptionProduct]
    ) -> Confirmed | None:
        """The purchase as the store's server reports it; None when it isn't a purchase of our products."""
        asked_at = await self.end_reads()
        if store == "google_play":
            purchase = await from_store(self.play_billing().fetch(proof))
            ref = token_ref(proof)
        else:
            found = await from_store(self.apple().purchase_of(proof))
            ref, purchase = found if found else ("", None)
        product = products.get(purchase.store_product_id) if purchase else None
        if purchase is None or product is None:
            return None
        return Confirmed(ref, purchase, product, asked_at)

    async def products(self, store: str) -> dict[str, SubscriptionProduct]:
        """Active products by their id in `store` (two rows today: one query for the whole call)."""
        products = await repo.active_products(self.session)
        return {store_id: p for p in products if (store_id := store_product_id(p, store))}

    async def link(self, user_id: uuid.UUID, store: str, confirmed: Confirmed) -> bool:
        """Saves the purchase on the person's account. False when it belongs to another account: one store
        purchase gives Premium to one account."""
        if names_another_account(confirmed.purchase.account_id, user_id):
            return False
        row = await repo.lock_ref(self.session, store, confirmed.ref)
        if row is None:
            row = new_row(user_id, store, confirmed)
            self.session.add(row)
            await self.session.flush()
        elif row.user_id != user_id:
            return False
        else:
            apply(row, confirmed.purchase, confirmed.product, confirmed.asked_at)
        # A revocation that arrived while the store was being asked found no row to end: end it now.
        revocations = await repo.unapplied_events(
            self.session, store, confirmed.ref, ENDS_AT_ONCE, confirmed.asked_at
        )
        for event in revocations:
            end_access(row, "revoked", event.received_at)
            mark_applied(event, row)
        return True

    # --- store notifications (webhooks) ---

    async def google_notification(self, authorization: str | None, push: PubSubPush) -> None:
        play = self.play_billing()
        await from_store(play.check_push(authorization))
        notification = parse_play(push.message.data)
        if notification is None or notification.package_name != play.package_name:
            return  # acknowledged, so Pub/Sub doesn't send it again; nothing of ours
        kind, token, payload = play_event(notification)
        ref = answer = None
        if token:
            ref = token_ref(token)
            if await self.asks_store("google_play", kind, ref):
                asked_at = await self.end_reads()
                answer = Answer(await from_store(play.fetch(token)), asked_at)
        await self.record("google_play", push.message.message_id, kind, ref, payload, answer)

    async def apple_notification(self, body: AppStoreNotification) -> None:
        app_store = self.apple()
        notice = await from_store(app_store.notice_of(body.signed_payload))
        kind = notice.notification_type[:64]
        ref = notice.original_transaction_id
        answer = None
        if ref and await self.asks_store("app_store", kind, ref):
            asked_at = await self.end_reads()
            answer = Answer(await from_store(app_store.fetch(ref, notice.environment)), asked_at)
        payload = {"subtype": notice.subtype}
        await self.record("app_store", notice.notification_id, kind, ref, payload, answer)

    async def asks_store(self, store: str, kind: str, ref: str) -> bool:
        """A revocation ends access whatever the store says. A refund is always checked: the purchase may be
        linked by the time it is applied, and only the store knows whether the current period was refunded.
        Other notifications only matter for a linked purchase."""
        if kind in ENDS_AT_ONCE:
            return False
        return kind in REFUNDS or await repo.is_linked(self.session, store, ref)

    async def record(
        self,
        store: str,
        event_id: str,
        kind: str,
        ref: str | None,
        payload: dict[str, Any],
        answer: Answer | None,
    ) -> None:
        """Stores the notification once and applies it to the purchase's row, if an account has linked it.
        `answer` is what the store said after the notification came (None when it wasn't asked)."""
        event = await repo.add_event(self.session, store, event_id, kind, ref, payload)
        if event is None:
            log.info("store_notification_repeated", store=store)
            return
        row = await repo.lock_ref(self.session, store, ref) if ref else None
        if row is not None:
            purchase = answer.purchase if answer else None
            if kind in ENDS_AT_ONCE:
                end_access(row, "revoked", event.received_at)
            elif kind in REFUNDS and not grants_access(purchase):
                # A refund of an older renewal leaves the current period paid: only a refund that leaves no
                # access ends it.
                end_access(row, "refunded", event.received_at)
            elif answer and purchase:
                product = (await self.products(store)).get(purchase.store_product_id)
                reopen = kind == REFUND_REVERSED and row.status == "refunded"
                apply(row, purchase, product, answer.asked_at, reopen)
            mark_applied(event, row)
        await self.session.commit()
        log.info("store_notification", store=store, kind=kind, applied=row is not None)

    # --- the hourly job ---

    async def reconcile(self) -> None:
        """Re-checks App Store rows near the end of their period with the store, in case a notification was
        lost; each row is committed on its own, and a notification applied meanwhile (a later answer) is
        kept. Google rows can't be re-checked (only a hash of the token is kept): notifications and
        the phone's restore keep them right, and a lapsed one is labelled expired."""
        now = datetime.now(UTC)
        if self.app_store is not None:
            products = await self.products("app_store")
            due = await repo.due_for_check(
                self.session,
                "app_store",
                ends_before=now + RECHECK_AHEAD,
                ends_after=now - RECHECK_BEHIND,
                checked_before=now - RECHECK_EVERY,
                limit=RECHECK_BATCH,
            )
            for ref, environment in due:
                asked_at = await self.end_reads()
                try:
                    purchase = await self.app_store.fetch(ref, cast(Environment, environment))
                except StoreUnavailable:
                    log.warning("reconcile_store_unavailable", store="app_store")
                    break  # the next hour tries again
                row = await repo.lock_ref(self.session, "app_store", ref)
                if row is not None:
                    if purchase is None:  # the store doesn't know it: nothing to change but the check time
                        row.last_verified_at = max(row.last_verified_at, asked_at)
                    else:
                        apply(row, purchase, products.get(purchase.store_product_id), asked_at)
                await self.session.commit()
        await repo.expire_lapsed(self.session, "google_play", now - LAPSED_AFTER)
        await self.session.commit()

    def play_billing(self) -> PlayBilling:
        if self.play is None:  # Google Play not set up here (PLAY_* unset)
            raise store_unavailable()
        return self.play

    def apple(self) -> AppStore:
        if self.app_store is None:  # App Store not set up here (APPSTORE_* unset)
            raise store_unavailable()
        return self.app_store


def new_row(user_id: uuid.UUID, store: str, confirmed: Confirmed) -> SubscriptionRow:
    purchase = confirmed.purchase
    return SubscriptionRow(
        user_id=user_id,
        store=store,
        original_transaction_ref=confirmed.ref,
        product_id=confirmed.product.id,
        status=purchase.status,
        started_at=purchase.started_at,
        current_period_end=purchase.current_period_end,
        auto_renews=purchase.auto_renews,
        environment=purchase.environment,
        last_verified_at=confirmed.asked_at,
    )


def apply(
    row: SubscriptionRow,
    purchase: StorePurchase,
    product: SubscriptionProduct | None,
    asked_at: datetime,
    reopen: bool = False,
) -> None:
    """The store's state, asked at `asked_at`, onto the row (the state machine's one transition).

    An answer asked before the row's last one is dropped: it would put back an older state. A refund or
    revocation stays until the store reports a paid period ending after the one that was refunded (Apple: the
    person subscribed again; Google: a paused subscription resumed and was paid), or `reopen` (Apple reversed
    the refund)."""
    if row.last_verified_at >= asked_at:
        return
    row.last_verified_at = asked_at
    if row.status in ENDED_BY_STORE and not reopen and not paid_again(row, purchase):
        return
    row.status = purchase.status
    row.current_period_end = purchase.current_period_end
    row.auto_renews = purchase.auto_renews
    row.environment = purchase.environment
    if product is not None:  # an upgrade or downgrade changes the product
        row.product_id = product.id


def paid_again(row: SubscriptionRow, purchase: StorePurchase) -> bool:
    return purchase.current_period_end > row.current_period_end and grants_access(purchase)


def end_access(row: SubscriptionRow, status: str, received_at: datetime) -> None:
    """A refund or revocation ends Premium at once, whatever the period end says. Store answers asked before
    the notification arrived are older than it (`apply` drops them)."""
    row.status = status
    row.auto_renews = False
    row.last_verified_at = max(row.last_verified_at, received_at)


def mark_applied(event: SubscriptionEvent, row: SubscriptionRow) -> None:
    event.subscription_id, event.processed_at = row.id, datetime.now(UTC)


def play_event(notification: PlayDeveloperNotification) -> tuple[str, str | None, dict[str, Any]]:
    """(event type, purchase token, payload) of a developer notification; the payload keeps only Google's
    type numbers."""
    change = notification.subscription_notification
    voided = notification.voided_purchase_notification
    if change:
        kind = "subscription_revoked" if change.notification_type == PLAY_REVOKED else "subscription"
        return kind, change.purchase_token, {"notification_type": change.notification_type}
    if voided and voided.product_type == PLAY_SUBSCRIPTION_PRODUCT:
        return "voided_purchase", voided.purchase_token, {"product_type": voided.product_type}
    return "other", None, {}


def parse_play(data: str) -> PlayDeveloperNotification | None:
    try:
        return PlayDeveloperNotification.model_validate_json(base64.b64decode(data, validate=True))
    except (ValueError, ValidationError):  # binascii.Error is a ValueError
        log.warning("store_notification_unreadable", store="google_play")
        return None
