"""User reports for the admin's Reports screen (DATA_MODEL §14; `POST /v1/reports` from the app)."""

import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, Index, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, Timestamps, UuidPk, max_length, one_of

REPORT_TYPES = ("content_error", "bug", "coach_answer")
REPORT_STATUSES = ("open", "in_review", "resolved")
# What a content error can be about: a catalogue key of one of these.
REPORT_TARGETS = ("exercise", "food", "program")


class UserReport(UuidPk, Timestamps, Base):
    __tablename__ = "user_reports"
    __table_args__ = (
        one_of("type", *REPORT_TYPES),
        one_of("status", *REPORT_STATUSES),
        one_of("target_type", *REPORT_TARGETS),
        max_length("target_id", 64),
        max_length("description", 1000),
        max_length("note", 1000),
        max_length("platform", 20),
        max_length("app_version", 20),
        # The Reports screen: newest first, often one status.
        Index("ix_user_reports_status_created_at", "status", "created_at"),
    )

    type: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="open")
    # Indexed: deleting an account sets it to NULL.
    reporter_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    target_type: Mapped[str | None] = mapped_column(Text)
    target_id: Mapped[str | None] = mapped_column(Text)
    coach_message_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("coach_messages.id", ondelete="SET NULL"), index=True
    )
    description: Mapped[str] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)
    # Indexed: deleting a staff account sets it to NULL.
    assigned_to: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    platform: Mapped[str | None] = mapped_column(Text)
    app_version: Mapped[str | None] = mapped_column(Text)
    resolved_at: Mapped[datetime | None]
