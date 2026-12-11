"""What the two store clients (`play_billing.py`, `app_store.py`) answer, in one shape (DECISIONS D-4)."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

Status = Literal["active", "in_grace", "on_hold", "cancelled", "expired", "refunded", "revoked"]
Environment = Literal["sandbox", "production"]


@dataclass(frozen=True)
class StorePurchase:
    """A subscription as the store's server reports it right now."""

    store_product_id: str
    status: Status
    started_at: datetime
    current_period_end: datetime
    auto_renews: bool
    environment: Environment
    # The account the phone named when buying (Apple appAccountToken, Google obfuscatedExternalAccountId):
    # our user id. None when the purchase didn't carry one.
    account_id: str | None = None


class StoreUnavailable(Exception):
    """The store's server couldn't be reached or failed (a retry may work)."""


class NotificationRefused(Exception):
    """A webhook call whose signature or token doesn't check out."""
