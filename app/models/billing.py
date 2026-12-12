"""Store products, subscriptions and store notifications (DATA_MODEL §13, DECISIONS D-4)."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import ForeignKey, Index, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, CatalogueKey, Timestamps, UuidPk, key_check, max_length, one_of
from app.models.auth import owner_fk

STORES = ("google_play", "app_store")
STATUSES = ("active", "in_grace", "on_hold", "cancelled", "expired", "refunded", "revoked")
# Premium = a row with one of these and current_period_end in the future (DATA_MODEL §13). A cancelled
# subscription keeps access until the end of the period paid for.
ACCESS_STATUSES = ("active", "in_grace", "cancelled")


class SubscriptionProduct(UuidPk, Timestamps, CatalogueKey, Base):
    __tablename__ = "subscription_products"
    __table_args__ = (key_check(), one_of("plan", "premium"), one_of("period", "month", "year"))

    plan: Mapped[str] = mapped_column(Text)
    period: Mapped[str] = mapped_column(Text)
    # From env (PLAY_PRODUCT_IDS / APPSTORE_PRODUCT_IDS) via `make seed`; NULL until the products exist.
    play_product_id: Mapped[str | None] = mapped_column(Text)
    app_store_product_id: Mapped[str | None] = mapped_column(Text)
    # An example only (subscription.json); real prices are shown from the stores.
    example_amount_inr: Mapped[int | None]
    active: Mapped[bool]


class Subscription(UuidPk, Timestamps, Base):
    """One store subscription, as the store's server last reported it. Never written from what the phone
    says (spec §26)."""

    __tablename__ = "subscriptions"
    __table_args__ = (
        UniqueConstraint("store", "original_transaction_ref"),
        Index("ix_subscriptions_user_id_status", "user_id", "status"),
        # The hourly reconcile: one store's rows by period end.
        Index("ix_subscriptions_store_current_period_end", "store", "current_period_end"),
        # The lapse sweep (repo.expire_lapsed): only rows that still say they give access, so it never
        # reads the ended ones that pile up over the years.
        Index(
            "ix_subscriptions_lapse_sweep",
            "store",
            "current_period_end",
            postgresql_where=text("status IN ('active', 'in_grace', 'cancelled')"),  # ACCESS_STATUSES
        ),
        one_of("store", *STORES),
        one_of("status", *STATUSES),
        one_of("environment", "sandbox", "production"),
        max_length("original_transaction_ref", 64),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk())
    store: Mapped[str] = mapped_column(Text)
    product_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("subscription_products.id", ondelete="RESTRICT"), index=True
    )
    status: Mapped[str] = mapped_column(Text)
    # Apple's originalTransactionId, or the SHA-256 (hex) of Google's purchase token: never the token.
    original_transaction_ref: Mapped[str] = mapped_column(Text)
    started_at: Mapped[datetime]
    current_period_end: Mapped[datetime]
    auto_renews: Mapped[bool]
    environment: Mapped[str] = mapped_column(Text)
    last_verified_at: Mapped[datetime]

    product: Mapped[SubscriptionProduct] = relationship(lazy="raise")


class SubscriptionEvent(UuidPk, Base):
    """A store notification received (webhook), kept so a retried delivery is applied once."""

    __tablename__ = "subscription_events"
    __table_args__ = (
        Index("ix_subscription_events_store_ref", "store", "ref"),
        Index("ix_subscription_events_received_at", "received_at"),  # the retention sweep
        one_of("store", *STORES),
        max_length("event_id", 128),
        max_length("event_type", 64),
        max_length("ref", 64),
    )

    store: Mapped[str] = mapped_column(Text)
    event_id: Mapped[str] = mapped_column(Text, unique=True)  # Pub/Sub messageId / Apple notificationUUID
    subscription_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("subscriptions.id", ondelete="CASCADE"), index=True
    )
    event_type: Mapped[str] = mapped_column(Text)
    # The purchase it is about, as subscriptions.original_transaction_ref, so a verify that links the purchase
    # after the notification arrived can still apply it. NULL when it names none.
    ref: Mapped[str | None] = mapped_column(Text)
    received_at: Mapped[datetime] = mapped_column(server_default=func.now())
    # NULL = nothing to apply (a test notification, or a purchase no account has verified yet).
    processed_at: Mapped[datetime | None]
    # Only the notification's kind; no token, transaction id or account id (ARCHITECTURE §18).
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
