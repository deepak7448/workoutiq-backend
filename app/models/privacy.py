"""Data exports and the account deletion log (DATA_MODEL §15, ARCHITECTURE §18)."""

import uuid
from datetime import datetime

from sqlalchemy import Index, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, Timestamps, UuidPk, one_of
from app.models.auth import owner_fk

EXPORT_STATUSES = ("queued", "building", "ready", "failed", "expired")
RUNNING_EXPORT = ("queued", "building")


class DataExport(UuidPk, Timestamps, Base):
    """One `POST /v1/me/export`: the worker builds a zip in the private bucket; it is served through short
    links until `expires_at`, then the file goes and the row stays a while (`retention`)."""

    __tablename__ = "data_exports"
    __table_args__ = (
        one_of("status", *EXPORT_STATUSES),
        # One running export per person (409 otherwise); the index makes it true under races too.
        Index(
            "uq_data_exports_user_id_running",
            "user_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'building')"),
        ),
        # The retention sweeps: files past their time, rows past theirs.
        Index("ix_data_exports_expires_at", "expires_at", postgresql_where=text("status = 'ready'")),
        Index("ix_data_exports_created_at", "created_at"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk(), index=True)
    status: Mapped[str] = mapped_column(Text, server_default="queued")
    object_key: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime | None]  # set when ready: the file is served until then


class DeletionLog(UuidPk, Base):
    """Survives the purge on purpose: a user id and dates, no personal data. After a backup restore every id
    here is purged again (docs/runbooks/restore.md). No foreign key, so the row outlives the account."""

    __tablename__ = "deletion_log"
    __table_args__ = (
        one_of("scope", "account"),
        # The daily sweep picks up purges that didn't finish, fewest attempts first.
        Index(
            "ix_deletion_log_unpurged",
            "purge_attempts",
            "requested_at",
            postgresql_where=text("purged_at IS NULL"),
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(unique=True)
    scope: Mapped[str] = mapped_column(Text, server_default="account")
    requested_at: Mapped[datetime] = mapped_column(server_default=func.now())
    purged_at: Mapped[datetime | None]
    # Counted by the daily sweep, so a purge that keeps failing goes behind newer ones.
    purge_attempts: Mapped[int] = mapped_column(server_default="0")
