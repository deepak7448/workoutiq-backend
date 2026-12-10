"""Store products (DATA_MODEL §13). Subscriptions themselves arrive in phase 8."""

from sqlalchemy import Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, CatalogueKey, Timestamps, UuidPk, key_check, one_of


class SubscriptionProduct(UuidPk, Timestamps, CatalogueKey, Base):
    __tablename__ = "subscription_products"
    __table_args__ = (key_check(), one_of("plan", "premium"), one_of("period", "month", "year"))

    plan: Mapped[str] = mapped_column(Text)
    period: Mapped[str] = mapped_column(Text)
    # Store product ids come from the stores (DECISIONS D-4); NULL until then.
    play_product_id: Mapped[str | None] = mapped_column(Text)
    app_store_product_id: Mapped[str | None] = mapped_column(Text)
    # An example only (subscription.json); real prices are shown from the stores.
    example_amount_inr: Mapped[int | None]
    active: Mapped[bool]
