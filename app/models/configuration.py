"""Server settings the admin can change without a deploy (DATA_MODEL §14). Every key has a row, seeded with
its default from app/schemas/meta.py `CONFIG_DEFAULTS`; admin edits update it."""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, one_of


class ConfigKey(StrEnum):
    """Every key the table may hold. Adding one needs its type and default in app/schemas/meta.py and a
    migration for the CHECK (a test compares them); `ensure_config_defaults` seeds its row."""

    COACH_ENABLED = "coach_enabled"
    FORM_CHECK_ENABLED = "form_check_enabled"
    MAINTENANCE_MESSAGE = "maintenance_message"
    MIN_APP_VERSION = "min_app_version"
    GRIEVANCE_CONTACT = "grievance_contact"  # who answers privacy requests (DECISIONS D-11)
    CATALOG_VERSION = "catalog_version"  # bumped by the seed whenever the catalogue changes (ETags follow it)
    CLIENT_NAMES = "client_names"
    LIMITS = "limits"
    IMAGE_SIZES = "image_sizes"  # stored photo and avatar sizes in px (DECISIONS D-14)
    PLANS = "plans"  # what the free plan gets (DECISIONS D-19)
    UPLOADS = "uploads"  # the largest photo a person may upload
    COACH = "coach"  # the AI coach's cost limits (DECISIONS D-2)
    # On the live server (ENV=prod), the accounts whose store sandbox purchases give Premium (2026-12-11).
    SANDBOX_PURCHASE_ACCOUNTS = "sandbox_purchase_accounts"
    RETENTION = "retention"  # how long the nightly purge keeps what it removes (DECISIONS D-9)
    OWN_ITEMS = "own_items"  # how many own foods and exercises a person may keep (2026-12-24)


class Configuration(Base):
    __tablename__ = "configuration"
    __table_args__ = (one_of("key", *ConfigKey),)

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB)
    updated_by: Mapped[uuid.UUID | None]
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())
