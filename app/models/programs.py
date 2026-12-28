"""Programs from the catalogue, people's custom routines and favourite exercises (DATA_MODEL §3).

A plan holds routines, a routine holds exercises, and the schedule says which routine runs on which
weekday."""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    Numeric,
    SmallInteger,
    Text,
    UniqueConstraint,
    and_,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.own_refs import own_ref
from app.db.base import Base, Timestamps, UuidPk, max_length, one_of
from app.models.catalogue import Exercise, WorkoutCategory
from app.models.workouts import ONE_EXERCISE, SUPERSET_RANGE, UserExercise, own_exercise_fk

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class WorkoutPlan(UuidPk, Timestamps, Base):
    __tablename__ = "workout_plans"
    __table_args__ = (
        one_of("kind", "program", "custom_routine"),
        one_of("access", "free", "premium"),
        one_of("status", "draft", "published"),
        CheckConstraint("key ~ '^[a-z0-9_]+$'", name="key_format"),
        CheckConstraint(
            "kind <> 'program' OR (owner_user_id IS NULL AND key IS NOT NULL AND category_id IS NOT NULL"
            " AND level IS NOT NULL AND days_per_week IS NOT NULL AND description IS NOT NULL)",
            # The public ProgramCard never has these null (the phone requires them).
            name="program_is_complete",
        ),
        CheckConstraint(
            "kind <> 'custom_routine' OR (owner_user_id IS NOT NULL AND client_id IS NOT NULL)",
            name="routine_has_owner",
        ),
        max_length("client_id", 64),
        max_length("source_routine_ref", 64),
        CheckConstraint("tz_offset_min BETWEEN -1080 AND 1080", name="tz_offset_min"),
        max_length("name", 80),
        max_length("description", 600),
        Index(
            "uq_workout_plans_owner_user_id_client_id",
            "owner_user_id",
            "client_id",
            unique=True,
            postgresql_where=text("owner_user_id IS NOT NULL"),
        ),
        Index("ix_workout_plans_kind_status", "kind", "status"),
    )

    kind: Mapped[str] = mapped_column(Text)
    # Catalogue programs only (`full_body_3day`).
    key: Mapped[str | None] = mapped_column(Text, unique=True)
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    client_id: Mapped[str | None] = mapped_column(Text)
    # A custom routine copied from a program routine ("Save as my routine"): that routine's key. The phone's
    # history of the copy uses it (Routine.sourceRoutineId).
    source_routine_ref: Mapped[str | None] = mapped_column(Text)
    # Custom routines: the offset the phone sent `created_at` with, so it comes back as sent (like workouts).
    tz_offset_min: Mapped[int | None] = mapped_column(SmallInteger)
    name: Mapped[str] = mapped_column(Text)
    category_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workout_categories.id"))
    level: Mapped[str | None] = mapped_column(Text)
    weeks: Mapped[int | None] = mapped_column(SmallInteger)
    days_per_week: Mapped[int | None] = mapped_column(SmallInteger)
    access: Mapped[str] = mapped_column(Text, server_default="free")
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="draft")
    archived_at: Mapped[datetime | None]
    # The staff member who last edited it (NULL once that account is purged).
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # Set by every admin edit; NULL = an untouched seed row, which the seed may update (DATA_MODEL §17).
    admin_edited_at: Mapped[datetime | None]

    category: Mapped[WorkoutCategory | None] = relationship(lazy="raise")
    # Live routines only: a removed program routine is archived, not deleted, so its id stays reserved.
    routines: Mapped[list["WorkoutPlanRoutine"]] = relationship(
        primaryjoin=lambda: and_(
            WorkoutPlan.id == WorkoutPlanRoutine.plan_id, WorkoutPlanRoutine.archived_at.is_(None)
        ),
        order_by=lambda: WorkoutPlanRoutine.position,
        lazy="raise",
    )
    schedule: Mapped[list["WorkoutPlanSchedule"]] = relationship(lazy="raise")


class WorkoutPlanRoutine(UuidPk, Timestamps, Base):
    __tablename__ = "workout_plan_routines"
    __table_args__ = (
        # Deferred, so the seed can reorder a program's routines inside one transaction.
        UniqueConstraint("plan_id", "position", deferrable=True, initially="DEFERRED"),
        Index("uq_workout_plan_routines_key", "key", unique=True, postgresql_where=text("key IS NOT NULL")),
        # An archived routine gives up its place in the program.
        CheckConstraint("(archived_at IS NULL) = (position IS NOT NULL)", name="position_if_live"),
        max_length("name", 80),
        max_length("focus", 60),
    )

    plan_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workout_plans.id", ondelete="CASCADE"))
    # Program routines: `fb_a`; logged workouts point at these.
    key: Mapped[str | None] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    focus: Mapped[str] = mapped_column(Text)
    estimated_minutes: Mapped[int] = mapped_column(SmallInteger)
    position: Mapped[int | None] = mapped_column(SmallInteger)
    # A program routine removed in the admin or from the seed files: kept so logged workouts' `routine_ref`
    # never names another routine (DECISIONS D-14, phase 9 round 2).
    archived_at: Mapped[datetime | None]

    exercises: Mapped[list["WorkoutPlanExercise"]] = relationship(
        order_by=lambda: WorkoutPlanExercise.position, lazy="raise"
    )


class WorkoutPlanExercise(UuidPk, Timestamps, Base):
    __tablename__ = "workout_plan_exercises"
    __table_args__ = (
        UniqueConstraint("routine_id", "position"),
        CheckConstraint("sets BETWEEN 1 AND 20", name="sets_range"),
        CheckConstraint("rest_s BETWEEN 0 AND 900", name="rest_s_range"),
        max_length("reps", 40),
        max_length("notes", 200),
        CheckConstraint(ONE_EXERCISE, name="one_exercise"),
        CheckConstraint(SUPERSET_RANGE, name="superset_range"),
    )

    routine_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workout_plan_routines.id", ondelete="CASCADE"))
    # RESTRICT: an exercise a program uses can't be deleted (PLAN.md v0.9 "Locked deletes").
    exercise_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("exercises.id", ondelete="RESTRICT"), index=True
    )
    # Custom routines only: one of the owner's own exercises instead.
    user_exercise_id: Mapped[uuid.UUID | None] = mapped_column(own_exercise_fk(), index=True)
    position: Mapped[int] = mapped_column(SmallInteger)
    sets: Mapped[int] = mapped_column(SmallInteger)
    # As written in the data, ranges included ("20-45 s").
    reps: Mapped[str] = mapped_column(Text)
    rest_s: Mapped[int] = mapped_column(SmallInteger)
    notes: Mapped[str | None] = mapped_column(Text)
    target_kg: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    # Custom routines only: rows with the same number are one superset.
    superset: Mapped[int | None] = mapped_column(SmallInteger)

    exercise: Mapped[Exercise | None] = relationship(lazy="joined")
    user_exercise: Mapped[UserExercise | None] = relationship(lazy="joined")

    @property
    def exercise_ref(self) -> str:
        """The id the apps use: the catalogue key, or `custom:<uuid>` for an own exercise."""
        if self.user_exercise is not None:
            return own_ref(self.user_exercise.client_uuid)
        if self.exercise is None:
            raise ValueError("a routine row without an exercise")  # CHECK one_exercise rules it out
        return self.exercise.key


class WorkoutPlanSchedule(Base):
    __tablename__ = "workout_plan_schedule"
    __table_args__ = (one_of("weekday", *WEEKDAYS),)

    plan_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workout_plans.id", ondelete="CASCADE"), primary_key=True
    )
    weekday: Mapped[str] = mapped_column(Text, primary_key=True)
    # NULL = rest day.
    routine_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workout_plan_routines.id", ondelete="CASCADE")
    )

    routine: Mapped[WorkoutPlanRoutine | None] = relationship(lazy="joined")


class FavoriteExercise(Base):
    __tablename__ = "favorite_exercises"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    # RESTRICT (and indexed for its check): an exercise someone kept can't be hard-deleted.
    exercise_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("exercises.id", ondelete="RESTRICT"), primary_key=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
