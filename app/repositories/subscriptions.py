"""Subscriptions, store products and store notifications. A person's rows are always read by `user_id`; the
store's reference (store, original_transaction_ref) is only used for what the store tells us."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, and_, exists, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.models.billing import ACCESS_STATUSES, Subscription, SubscriptionEvent, SubscriptionProduct


def gives_access(sandbox_counts: bool) -> ColumnElement[bool]:
    """DATA_MODEL §13: Premium = a status that keeps access and a period that hasn't ended; a store sandbox
    (test) purchase only when `sandbox_counts` (ConfigKey.SANDBOX_PURCHASE_ACCOUNTS on the live server)."""
    access = and_(Subscription.status.in_(ACCESS_STATUSES), Subscription.current_period_end > func.now())
    return access if sandbox_counts else and_(access, Subscription.environment == "production")


async def has_access(session: AsyncSession, user_id: uuid.UUID, sandbox_counts: bool) -> bool:
    """The premium check: one lookup on ix_subscriptions_user_id_status."""
    query = select(exists().where(Subscription.user_id == user_id, gives_access(sandbox_counts)))
    return bool(await session.scalar(query))


async def current(
    session: AsyncSession, user_id: uuid.UUID, sandbox_counts: bool
) -> tuple[Subscription, bool] | None:
    """(row, gives access) for the person's subscription that gives access (the latest-ending), else their
    latest one."""
    access = gives_access(sandbox_counts).label("access")
    query = (
        select(Subscription, access)
        .where(Subscription.user_id == user_id)
        .options(joinedload(Subscription.product))
        .order_by(access.desc(), Subscription.current_period_end.desc())
        .limit(1)
    )
    row = (await session.execute(query)).first()
    return (row[0], row[1]) if row else None


async def renewing_store(session: AsyncSession, user_id: uuid.UUID) -> str | None:
    """The store of a subscription that will bill again (it renews and hasn't ended), if any."""
    query = (
        select(Subscription.store)
        .where(
            Subscription.user_id == user_id,
            Subscription.auto_renews,
            Subscription.status.in_(("active", "in_grace", "on_hold")),
        )
        .limit(1)
    )
    return await session.scalar(query)


async def active_products(session: AsyncSession) -> list[SubscriptionProduct]:
    query = select(SubscriptionProduct).where(SubscriptionProduct.active).order_by(SubscriptionProduct.key)
    return list(await session.scalars(query))


async def lock_ref(session: AsyncSession, store: str, ref: str) -> Subscription | None:
    """Takes the purchase's lock until commit, then reads its row (None before it is linked).

    A transaction-scoped advisory lock rather than a row lock: it also covers a purchase with no row yet, so
    a verify linking it and a notification about it never pass each other (whichever comes second sees what
    the first committed)."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"purchase:{store}:{ref}"}
    )
    query = (
        select(Subscription)
        .where(Subscription.store == store, Subscription.original_transaction_ref == ref)
        .execution_options(populate_existing=True)
    )
    return await session.scalar(query)


async def clock(session: AsyncSession) -> datetime:
    """The database's time now (not the transaction's start, as now() would give)."""
    return await session.scalar(select(func.clock_timestamp()))  # type: ignore[return-value]


async def is_linked(session: AsyncSession, store: str, ref: str) -> bool:
    query = select(exists().where(Subscription.store == store, Subscription.original_transaction_ref == ref))
    return bool(await session.scalar(query))


async def add_event(
    session: AsyncSession,
    store: str,
    event_id: str,
    event_type: str,
    ref: str | None,
    payload: dict[str, Any],
) -> SubscriptionEvent | None:
    """None when this notification was received before (a store's retry): it must not be applied twice."""
    statement = (
        insert(SubscriptionEvent)
        .values(store=store, event_id=event_id, event_type=event_type, ref=ref, payload=payload)
        .on_conflict_do_nothing(index_elements=["event_id"])
        .returning(SubscriptionEvent)
    )
    return await session.scalar(statement)


async def unapplied_events(
    session: AsyncSession, store: str, ref: str, event_types: frozenset[str], since: datetime
) -> list[SubscriptionEvent]:
    """Notifications of these types about the purchase, received since `since` and not applied (it had no
    row yet)."""
    query = select(SubscriptionEvent).where(
        SubscriptionEvent.store == store,
        SubscriptionEvent.ref == ref,
        SubscriptionEvent.event_type.in_(event_types),
        SubscriptionEvent.received_at >= since,
        SubscriptionEvent.processed_at.is_(None),
    )
    return list(await session.scalars(query))


async def due_for_check(
    session: AsyncSession,
    store: str,
    ends_before: datetime,
    ends_after: datetime,
    checked_before: datetime,
    limit: int,
) -> list[tuple[str, str]]:
    """(ref, environment) of rows that may have changed at the store without a notification reaching us:
    their period ends soon or ended lately, and nobody checked them in a while. Oldest check first."""
    query = (
        select(Subscription.original_transaction_ref, Subscription.environment)
        .where(
            Subscription.store == store,
            Subscription.status.in_((*ACCESS_STATUSES, "on_hold")),
            Subscription.current_period_end.between(ends_after, ends_before),
            Subscription.last_verified_at < checked_before,
        )
        .order_by(Subscription.last_verified_at)
        .limit(limit)
    )
    return [(ref, environment) for ref, environment in await session.execute(query)]


async def expire_lapsed(session: AsyncSession, store: str, ended_before: datetime) -> None:
    """Labels rows whose period ended with no word from the store as expired (access already ended with the
    period). On hold is left alone: the store ends it itself, or the payment goes through. Reads only
    ix_subscriptions_lapse_sweep (rows that still say they give access)."""
    await session.execute(
        update(Subscription)
        .where(
            Subscription.store == store,
            Subscription.status.in_(ACCESS_STATUSES),
            Subscription.current_period_end < ended_before,
        )
        .values(status="expired", updated_at=func.now())
    )
