"""Server settings the admin can change without a deploy (DATA_MODEL §14). Defaults are in admin_demo.json
`app_config`; a saved row wins."""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, one_of


class ConfigKey(StrEnum):
    """Every key the table may hold. Adding one needs a migration for the CHECK (a test compares them)."""

    COACH_ENABLED = "coach_enabled"
    FORM_CHECK_ENABLED = "form_check_enabled"
    MAINTENANCE_MESSAGE = "maintenance_message"
    MIN_APP_VERSION = "min_app_version"
    GRIEVANCE_CONTACT = "grievance_contact"
    CATALOG_VERSION = "catalog_version"  # bumped by the seed whenever the catalogue changes (ETags follow it)
    CLIENT_NAMES = "client_names"
    LIMITS = "limits"


class Configuration(Base):
    __tablename__ = "configuration"
    __table_args__ = (one_of("key", *ConfigKey),)

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB)
    updated_by: Mapped[uuid.UUID | None]
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())
