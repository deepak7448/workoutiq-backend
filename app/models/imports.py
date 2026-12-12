"""Workouts imported from the health app and heart-rate summaries (DATA_MODEL §4, §5).

Both point at what they belong to by the phone's own ids (a workout's client_uuid, a health record's id),
never by a server id: the phone may send them in any order, and every lookup also matches `user_id`, so a
reference can only ever reach the caller's own rows."""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, Index, Integer, SmallInteger, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, Timestamps, UuidPk, max_length, one_of
from app.models.auth import owner_fk

PLATFORMS = ("health_connect", "healthkit")
IMPORT_TYPES = ("strength_training", "walking", "other")
DUPLICATE_CHOICES = ("merge", "keep_both")
HR_KINDS = ("workout", "imported")
# The phone keeps only readings in this range (hr_parse.dart, hr_summary.dart).
MIN_BPM, MAX_BPM = 25, 250


class ImportedWorkout(UuidPk, Timestamps, Base):
    __tablename__ = "imported_workouts"
    __table_args__ = (
        UniqueConstraint("user_id", "source_platform", "source_record_id"),
        one_of("source_platform", *PLATFORMS),
        one_of("type", *IMPORT_TYPES),
        one_of("duplicate_choice", *DUPLICATE_CHOICES),
        max_length("source_record_id", 255),
        max_length("recorded_by", 120),
        max_length("note", 500),
        CheckConstraint("duration_s BETWEEN 1 AND 86400", name="duration_s"),
        CheckConstraint("tz_offset_min BETWEEN -1080 AND 1080", name="tz_offset_min"),
        # The import list and History: newest first, keyset on (started_at, id).
        Index("ix_imported_workouts_user_id_started_at_id", "user_id", "started_at", "id"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk())
    source_platform: Mapped[str] = mapped_column(Text)
    source_record_id: Mapped[str] = mapped_column(Text)
    type: Mapped[str] = mapped_column(Text)
    started_at: Mapped[datetime]
    tz_offset_min: Mapped[int] = mapped_column(SmallInteger)
    duration_s: Mapped[int] = mapped_column(Integer)
    recorded_by: Mapped[str | None] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)
    # NULL = not chosen yet (held out of History while it overlaps a workout).
    duplicate_choice: Mapped[str | None] = mapped_column(Text)
    # The logged workout it overlaps, as the phone said; it may reach the server later than the import.
    overlaps_workout_client_uuid: Mapped[uuid.UUID | None]


class HeartRateSummary(UuidPk, Timestamps, Base):
    """Stored only while the person's "Save heart rate to your account" switch is on (DECISIONS D-16)."""

    __tablename__ = "heart_rate_summaries"
    __table_args__ = (
        UniqueConstraint("user_id", "subject_kind", "subject_ref"),
        one_of("subject_kind", *HR_KINDS),
        max_length("subject_ref", 270),  # "health_connect:" + a 255-character record id
        max_length("device_name", 248),
        CheckConstraint(f"average_bpm BETWEEN {MIN_BPM} AND {MAX_BPM}", name="average_bpm"),
        CheckConstraint(f"max_bpm BETWEEN {MIN_BPM} AND {MAX_BPM}", name="max_bpm"),
        CheckConstraint("max_bpm >= average_bpm", name="max_not_below_average"),
        # GET /v1/me/heart-rate: newest first, keyset on (created_at, id).
        Index("ix_heart_rate_summaries_user_id_created_at_id", "user_id", "created_at", "id"),
        # The nightly sweep of `workout` summaries whose workout never arrived (retention.py).
        Index(
            "ix_heart_rate_summaries_workout_created_at",
            "created_at",
            postgresql_where=text("subject_kind = 'workout'"),
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk())
    subject_kind: Mapped[str] = mapped_column(Text)
    # The workout's client_uuid (lower-case text), or "{platform}:{record id}" for an import.
    subject_ref: Mapped[str] = mapped_column(Text)
    average_bpm: Mapped[int] = mapped_column(SmallInteger)
    max_bpm: Mapped[int] = mapped_column(SmallInteger)
    # The device's name as shown, never its address (wearables.json).
    device_name: Mapped[str | None] = mapped_column(Text)
