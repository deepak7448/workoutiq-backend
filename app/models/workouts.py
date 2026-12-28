"""Finished workouts from the phone, their sets, the person's own exercises, and what is derived from them
(DATA_MODEL §4, §10)."""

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
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, Timestamps, UuidPk, max_length, one_of
from app.models.auth import owner_fk
from app.models.catalogue import EXERCISE_TYPES, AnatomicalMuscle, Equipment

SET_METHODS = ("manual", "camera", "imu", "watch", "fused")
RECORD_TYPES = ("heaviest_set", "best_e1rm", "most_reps_bodyweight")
# A block, a routine row or a record names a catalogue exercise or one of the person's own, never both.
ONE_EXERCISE = "num_nonnulls(exercise_id, user_exercise_id) = 1"
SUPERSET_RANGE = "superset BETWEEN 1 AND 50"


def own_exercise_fk() -> ForeignKey:
    """Checked at commit: deleting an account cascades to the exercise and to what uses it in one statement,
    in no set order, so a check at once could fire first. The app never deletes one in use."""
    return ForeignKey("user_exercises.id", deferrable=True, initially="DEFERRED")


class UserExercise(UuidPk, Timestamps, Base):
    """One of the person's own exercises (API.md §7a). Deleting one that a workout or routine still uses only
    marks it `deleted_at`, so history keeps its name; the nightly purge removes it once nothing uses it."""

    __tablename__ = "user_exercises"
    __table_args__ = (
        UniqueConstraint("user_id", "client_uuid"),
        max_length("name", 80),
        one_of("exercise_type", *EXERCISE_TYPES),
        one_of("unit", "reps", "time"),
        # The nightly purge's sweep of deleted ones.
        Index("ix_user_exercises_deleted_at", "deleted_at", postgresql_where=text("deleted_at IS NOT NULL")),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk())
    client_uuid: Mapped[uuid.UUID]
    name: Mapped[str] = mapped_column(Text)
    equipment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("equipment.id", ondelete="RESTRICT"), index=True
    )
    exercise_type: Mapped[str] = mapped_column(Text)
    unit: Mapped[str] = mapped_column(Text)  # what a set's `reps` holds: reps, or seconds
    favorited_at: Mapped[datetime | None]
    deleted_at: Mapped[datetime | None]

    equipment: Mapped[Equipment] = relationship(lazy="raise")
    muscles: Mapped[list["UserExerciseMuscle"]] = relationship(
        order_by=lambda: UserExerciseMuscle.position, lazy="raise"
    )


class UserExerciseMuscle(Base):
    """Like `exercise_muscles`: one primary muscle, then the secondary ones in the order sent."""

    __tablename__ = "user_exercise_muscles"
    __table_args__ = (one_of("role", "primary", "secondary"),)

    user_exercise_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user_exercises.id", ondelete="CASCADE"), primary_key=True
    )
    muscle_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("anatomical_muscles.id", ondelete="RESTRICT"), primary_key=True, index=True
    )
    role: Mapped[str] = mapped_column(Text)
    position: Mapped[int] = mapped_column(SmallInteger)

    muscle: Mapped[AnatomicalMuscle] = relationship(lazy="joined")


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
        # The admin dashboard's counts over everyone's recent workouts.
        Index("ix_user_workouts_started_at", "started_at"),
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
    __table_args__ = (
        UniqueConstraint("user_workout_id", "position"),
        CheckConstraint(ONE_EXERCISE, name="one_exercise"),
        CheckConstraint(SUPERSET_RANGE, name="superset_range"),
    )

    user_workout_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("user_workouts.id", ondelete="CASCADE"))
    # An exercise in someone's history can't be hard-deleted.
    exercise_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("exercises.id", ondelete="RESTRICT"), index=True
    )
    user_exercise_id: Mapped[uuid.UUID | None] = mapped_column(own_exercise_fk(), index=True)
    position: Mapped[int] = mapped_column(SmallInteger)  # 0-based, the payload's order
    # Exercises with the same number are one superset. Stored as sent: the phone owns the grouping.
    superset: Mapped[int | None] = mapped_column(SmallInteger)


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
        UniqueConstraint("user_id", "user_exercise_id", "record_type"),
        CheckConstraint(ONE_EXERCISE, name="one_exercise"),
        one_of("record_type", *RECORD_TYPES),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk())
    # Indexed for the RESTRICT check when an exercise is deleted.
    exercise_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("exercises.id", ondelete="RESTRICT"), index=True
    )
    # Derived data: goes with the own exercise.
    user_exercise_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("user_exercises.id", ondelete="CASCADE"), index=True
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


# A view (logged and imported workouts) made by migration 0001. It sits on its own MetaData so Alembic doesn't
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
