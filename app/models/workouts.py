"""Finished workouts from the phone, their sets, and what is derived from them (DATA_MODEL §4, §10)."""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    SmallInteger,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, Timestamps, UuidPk, max_length, one_of
from app.models.auth import owner_fk

SET_METHODS = ("manual", "camera", "imu", "watch", "fused")
RECORD_TYPES = ("heaviest_set", "best_e1rm", "most_reps_bodyweight")


class UserWorkout(UuidPk, Timestamps, Base):
    __tablename__ = "user_workouts"
    __table_args__ = (
        UniqueConstraint("user_id", "client_uuid"),
        max_length("local_id", 64),
        max_length("routine_ref", 64),
        max_length("name", 80),
        max_length("notes", 2000),
        CheckConstraint("duration_s BETWEEN 1 AND 86400", name="duration_s"),
        CheckConstraint("tz_offset_min BETWEEN -1080 AND 1080", name="tz_offset_min"),
        # History pages: newest first, keyset on (started_at, id).
        Index("ix_user_workouts_user_id_started_at_id", "user_id", "started_at", "id"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk())
    client_uuid: Mapped[uuid.UUID]
    local_id: Mapped[str | None] = mapped_column(Text)
    # A program routine key or a custom routine id that may exist only on the phone, so not a foreign key.
    routine_ref: Mapped[str | None] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    started_at: Mapped[datetime]
    # The offset the phone sent, so the workout goes back out with the same local time.
    tz_offset_min: Mapped[int] = mapped_column(SmallInteger)
    duration_s: Mapped[int] = mapped_column(Integer)
    notes: Mapped[str | None] = mapped_column(Text)
    received_at: Mapped[datetime] = mapped_column(server_default=func.now())


class WorkoutExercise(UuidPk, Timestamps, Base):
    __tablename__ = "workout_exercises"
    __table_args__ = (UniqueConstraint("user_workout_id", "position"),)

    user_workout_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("user_workouts.id", ondelete="CASCADE"))
    # An exercise in someone's history can't be hard-deleted.
    exercise_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("exercises.id", ondelete="RESTRICT"), index=True
    )
    position: Mapped[int] = mapped_column(SmallInteger)  # 0-based, the payload's order


class WorkoutSet(UuidPk, Timestamps, Base):
    __tablename__ = "workout_sets"
    __table_args__ = (
        UniqueConstraint("user_workout_id", "client_uuid"),
        CheckConstraint("kg BETWEEN 0 AND 1000", name="kg"),
        CheckConstraint("reps BETWEEN 0 AND 3600", name="reps"),
        CheckConstraint("auto_reps BETWEEN 0 AND 3600", name="auto_reps"),
        CheckConstraint("confidence BETWEEN 0 AND 1", name="confidence"),
        # A logged set has reps and a skipped one has none. The phone gives every logged set a client_uuid;
        # skipped ones may have none.
        CheckConstraint("done = (reps IS NOT NULL)", name="reps_when_done"),
        CheckConstraint("client_uuid IS NOT NULL OR NOT done", name="done_has_client_uuid"),
        one_of("method", *SET_METHODS),
        Index("ix_workout_sets_workout_exercise_id_position", "workout_exercise_id", "position"),
    )

    user_workout_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("user_workouts.id", ondelete="CASCADE"))
    workout_exercise_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workout_exercises.id", ondelete="CASCADE")
    )
    client_uuid: Mapped[uuid.UUID | None]
    position: Mapped[int] = mapped_column(SmallInteger)  # 1-based within the exercise
    kg: Mapped[Decimal] = mapped_column(Numeric(6, 2))  # per dumbbell; bodyweight 0
    reps: Mapped[int | None] = mapped_column(Integer)  # seconds for timed exercises
    done: Mapped[bool]
    method: Mapped[str] = mapped_column(Text, server_default="manual")
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(4, 3))
    corrected: Mapped[bool] = mapped_column(server_default="false")
    # The automatic count before the person's correction; DELETE /v1/me/auto-reps clears only this.
    auto_reps: Mapped[int | None] = mapped_column(Integer)


class ProgressRecord(UuidPk, Timestamps, Base):
    """The current best of each record type per exercise, rebuilt by `refresh_progress_records`."""

    __tablename__ = "progress_records"
    __table_args__ = (
        UniqueConstraint("user_id", "exercise_id", "record_type"),
        one_of("record_type", *RECORD_TYPES),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk())
    # Indexed for the RESTRICT check when an exercise is deleted.
    exercise_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("exercises.id", ondelete="RESTRICT"), index=True
    )
    record_type: Mapped[str] = mapped_column(Text)
    # kg, reps, or the estimated 1RM (an estimate: label it wherever it is shown).
    value: Mapped[Decimal] = mapped_column(Numeric(7, 2))
    kg: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    reps: Mapped[int] = mapped_column(Integer)
    workout_set_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workout_sets.id", ondelete="CASCADE"), index=True
    )
    achieved_at: Mapped[datetime]


class RecoveryLog(Base):
    """A cache of per-muscle load (filled from phase 5); the status is worked out at read time."""

    __tablename__ = "recovery_logs"

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk(), primary_key=True)
    muscle_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("anatomical_muscles.id"), primary_key=True)
    last_trained_at: Mapped[datetime]
    load_72h: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    computed_at: Mapped[datetime]


# A view made by migration 0003 (imports join it in phase 4a). It sits on its own MetaData so Alembic doesn't
# try to create it as a table.
workout_history = Table(
    "workout_history",
    MetaData(),
    # Never NULL; saying so lets the keyset pager trust the sort columns.
    Column("id", Uuid, nullable=False),
    Column("user_id", Uuid),
    Column("client_uuid", Uuid),
    Column("source", Text),
    Column("name", Text),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("tz_offset_min", SmallInteger),
    Column("duration_s", Integer),
    Column("exercise_count", Integer),
    Column("set_count", Integer),
)
