"""Activity from the health app (DATA_MODEL §6, §7; DECISIONS D-8 option A).

The server keeps only daily totals and sessions, never the health app's raw records, and only while the
person's "Save activity to your account" switch is on. Goals are the person's own settings and stay when the
switch goes off."""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, Index, Integer, Numeric, SmallInteger, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, Timestamps, UuidPk, max_length, one_of
from app.models.auth import owner_fk
from app.models.imports import PLATFORMS

METRICS = ("steps", "distance", "active_energy", "exercise_duration", "sleep_duration")
SESSION_TYPES = ("walking", "running", "cycling", "other")
GOAL_METRICS = ("steps", "active_minutes")
GOAL_PERIODS = ("daily", "weekly")
# What one metric can hold, in its stored unit (count, m, kcal, min, min); numeric(9,2) fits the largest.
AMOUNT = Numeric(9, 2)


class ConnectedHealthSource(UuidPk, Timestamps, Base):
    """What the person allowed the phone to read from one health platform (ARCHITECTURE §18)."""

    __tablename__ = "connected_health_sources"
    __table_args__ = (
        UniqueConstraint("user_id", "platform"),
        one_of("platform", *PLATFORMS),
        one_of("status", "connected", "disconnected"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk())
    platform: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    # wearables.json data type ids, e.g. steps_read.
    granted_types: Mapped[list[str]] = mapped_column(ARRAY(Text))
    last_sync_at: Mapped[datetime | None]


class ActivityDailySummary(UuidPk, Timestamps, Base):
    """One metric's total for one local day, as the health platform added it up. No row = no data; a 0 is a
    real zero."""

    __tablename__ = "activity_daily_summaries"
    __table_args__ = (
        # Also the index for a person's days (daily, weekly and monthly reads).
        UniqueConstraint("user_id", "day", "metric"),
        one_of("metric", *METRICS),
        one_of("source_platform", *PLATFORMS),
        CheckConstraint("value >= 0", name="value"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk())
    day: Mapped[date]
    metric: Mapped[str] = mapped_column(Text)
    value: Mapped[Decimal] = mapped_column(AMOUNT)
    # Who sent it last (attribution, and what a disconnect with delete_data removes).
    source_platform: Mapped[str] = mapped_column(Text)


class ActivitySession(UuidPk, Timestamps, Base):
    __tablename__ = "activity_sessions"
    __table_args__ = (
        UniqueConstraint("user_id", "source_platform", "source_record_id"),
        one_of("source_platform", *PLATFORMS),
        one_of("session_type", *SESSION_TYPES),
        max_length("source_record_id", 255),
        max_length("source_app", 120),
        CheckConstraint("duration_s BETWEEN 1 AND 86400", name="duration_s"),
        CheckConstraint("tz_offset_min BETWEEN -1080 AND 1080", name="tz_offset_min"),
        CheckConstraint("distance_m >= 0", name="distance_m"),
        CheckConstraint("active_energy_kcal >= 0", name="active_energy_kcal"),
        # The session list (newest first, keyset on (started_at, id)) and the weekly/monthly windows.
        Index("ix_activity_sessions_user_id_started_at_id", "user_id", "started_at", "id"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk())
    source_platform: Mapped[str] = mapped_column(Text)
    source_record_id: Mapped[str] = mapped_column(Text)
    session_type: Mapped[str] = mapped_column(Text)
    started_at: Mapped[datetime]
    # The offset the phone sent: the session's local day comes from it.
    tz_offset_min: Mapped[int] = mapped_column(SmallInteger)
    duration_s: Mapped[int] = mapped_column(Integer)
    # NULL = the platform didn't give one (never 0 for missing).
    distance_m: Mapped[Decimal | None] = mapped_column(AMOUNT)
    active_energy_kcal: Mapped[Decimal | None] = mapped_column(AMOUNT)
    source_app: Mapped[str | None] = mapped_column(Text)


class ActivityGoal(UuidPk, Timestamps, Base):
    __tablename__ = "activity_goals"
    __table_args__ = (
        one_of("metric", *GOAL_METRICS),
        one_of("period", *GOAL_PERIODS),
        CheckConstraint("target BETWEEN 1 AND 1400000", name="target"),
        # One active goal per metric and period; POST replaces it.
        Index(
            "uq_activity_goals_active",
            "user_id",
            "metric",
            "period",
            unique=True,
            postgresql_where=text("active"),
        ),
        Index("ix_activity_goals_user_id", "user_id"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk())
    metric: Mapped[str] = mapped_column(Text)
    target: Mapped[int] = mapped_column(Integer)
    period: Mapped[str] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(server_default="true")
