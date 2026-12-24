"""Reads behind Progress and Recovery (progress.json rules), computed from the person's workouts in SQL so
only the totals leave the database. Every query is scoped to the owner."""

import typing
import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Date,
    Float,
    Interval,
    Numeric,
    Row,
    Select,
    and_,
    case,
    cast,
    func,
    literal_column,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.instants import MAX_OFFSET
from app.models.auth import Profile
from app.models.body import BodyMeasurement
from app.models.catalogue import STRENGTH_TYPES, AnatomicalMuscle, MuscleGroup
from app.models.programs import WorkoutPlan, WorkoutPlanSchedule
from app.models.workouts import ProgressRecord, UserWorkout, WorkoutExercise, WorkoutSet
from app.repositories.own_exercises import (
    BLOCK_EXERCISE,
    EXERCISE_REF,
    EXERCISE_TYPE,
    exercise_muscles,
    join_exercises,
)

MINUTE = literal_column("interval '1 minute'", Interval)
SECOND = literal_column("interval '1 second'", Interval)
# The person's local day of a workout: its start in the offset the phone sent.
LOCAL_DAY = cast(func.timezone("UTC", UserWorkout.started_at + UserWorkout.tz_offset_min * MINUTE), Date)
ENDED_AT = UserWorkout.started_at + UserWorkout.duration_s * SECOND


def local_days(first: date, last: date) -> list[Any]:
    """Workouts whose local day is in [first, last]. The UTC bounds are widened by the largest offset so the
    (user_id, started_at) index still does the range."""
    start = datetime.combine(first, time(), UTC) - MAX_OFFSET
    end = datetime.combine(last + timedelta(days=1), time(), UTC) + MAX_OFFSET
    return [UserWorkout.started_at >= start, UserWorkout.started_at < end, LOCAL_DAY.between(first, last)]


async def first_day(session: AsyncSession, user_id: uuid.UUID) -> date | None:
    """The local day of the person's first workout."""
    query = select(LOCAL_DAY).where(UserWorkout.user_id == user_id).order_by(UserWorkout.started_at).limit(1)
    return await session.scalar(query)


async def weekly_totals(
    session: AsyncSession, user_id: uuid.UUID, first: date, last: date
) -> Sequence[Row[Any]]:
    """(week_start, workouts, sets, volume_kg, seconds) per local week (Monday) with workouts. Every done
    set counts; only strength exercises add volume."""
    volume = func.sum(WorkoutSet.kg * WorkoutSet.reps).filter(EXERCISE_TYPE.in_(STRENGTH_TYPES))
    sets = (
        select(
            cast(func.date_trunc("week", LOCAL_DAY), Date).label("week_start"),
            UserWorkout.duration_s,
            func.count(WorkoutSet.id).label("sets"),
            func.coalesce(volume, 0).label("volume"),
        )
        .outerjoin(WorkoutSet, and_(WorkoutSet.user_workout_id == UserWorkout.id, WorkoutSet.done))
        .outerjoin(WorkoutExercise, WorkoutExercise.id == WorkoutSet.workout_exercise_id)
    )
    per_workout = (
        join_exercises(sets, WorkoutExercise.exercise_id, WorkoutExercise.user_exercise_id)
        .where(UserWorkout.user_id == user_id, *local_days(first, last))
        .group_by(UserWorkout.id)
        .subquery()
    )
    query = (
        select(
            per_workout.c.week_start,
            func.count().label("workouts"),
            func.sum(per_workout.c.sets).label("sets"),
            func.sum(per_workout.c.volume).label("volume_kg"),
            func.sum(per_workout.c.duration_s).label("seconds"),
        )
        .group_by(per_workout.c.week_start)
        .order_by(per_workout.c.week_start)
    )
    return (await session.execute(query)).all()


def e1rm_of_set(valid_reps: tuple[int, int]) -> Any:
    """Epley (progress.json strength.estimated_1rm): kg x (1 + reps / 30); 1 rep is the kg itself."""
    low, high = valid_reps
    reps = cast(WorkoutSet.reps, Numeric)
    estimate = case((WorkoutSet.reps == 1, WorkoutSet.kg), else_=WorkoutSet.kg * (1 + reps / 30))
    return case((and_(WorkoutSet.kg > 0, WorkoutSet.reps.between(low, high)), estimate))


async def e1rm_series(
    session: AsyncSession, user_id: uuid.UUID, first: date, last: date, valid_reps: tuple[int, int]
) -> Sequence[Row[Any]]:
    """(exercise id, local day, best estimated 1RM) per strength exercise block with an estimate, oldest
    first."""
    best = func.max(e1rm_of_set(valid_reps))
    key = EXERCISE_REF.label("key")
    query = (
        select(key, LOCAL_DAY.label("day"), cast(best, Float).label("e1rm"))
        .join(WorkoutExercise, WorkoutExercise.user_workout_id == UserWorkout.id)
        .join(WorkoutSet, and_(WorkoutSet.workout_exercise_id == WorkoutExercise.id, WorkoutSet.done))
    )
    query = (
        join_exercises(query, WorkoutExercise.exercise_id, WorkoutExercise.user_exercise_id)
        .where(
            UserWorkout.user_id == user_id,
            EXERCISE_TYPE.in_(STRENGTH_TYPES),
            *local_days(first, last),
        )
        .group_by(WorkoutExercise.id, key, UserWorkout.started_at, UserWorkout.tz_offset_min)
        .having(best.is_not(None))
        .order_by(key, UserWorkout.started_at)
    )
    return (await session.execute(query)).all()


async def records(session: AsyncSession, user_id: uuid.UUID) -> Sequence[Row[ProgressRecord, str, date, int]]:
    """Current records with the exercise's id, and the local day and UTC offset of the workout that set them,
    newest first. Only strength exercises: an admin (or the person, for an own one) may have changed the type
    since."""
    key = EXERCISE_REF.label("key")
    query = (
        select(ProgressRecord, key, LOCAL_DAY.label("day"), UserWorkout.tz_offset_min)
        .join(WorkoutSet, WorkoutSet.id == ProgressRecord.workout_set_id)
        .join(UserWorkout, UserWorkout.id == WorkoutSet.user_workout_id)
    )
    query = (
        join_exercises(query, ProgressRecord.exercise_id, ProgressRecord.user_exercise_id)
        .where(ProgressRecord.user_id == user_id, EXERCISE_TYPE.in_(STRENGTH_TYPES))
        .order_by(ProgressRecord.achieved_at.desc(), key, ProgressRecord.record_type)
    )
    return (await session.execute(query)).all()


async def planned_days(session: AsyncSession, user_id: uuid.UUID) -> tuple[int, list[date]]:
    """progress.json consistency: the active program's days per week, and the day each custom routine with a
    weekday was made (it counts from that week on)."""
    program_days = await session.scalar(
        select(WorkoutPlan.days_per_week)
        .join(Profile, Profile.active_plan_id == WorkoutPlan.id)
        .where(Profile.user_id == user_id)
    )
    scheduled = select(WorkoutPlanSchedule.plan_id).where(WorkoutPlanSchedule.plan_id == WorkoutPlan.id)
    query = select(cast(WorkoutPlan.created_at, Date)).where(
        WorkoutPlan.owner_user_id == user_id, WorkoutPlan.kind == "custom_routine", scheduled.exists()
    )
    return program_days or 0, list((await session.scalars(query)).all())


# Only rows with a weight are read, so it is never null here.
WeightRow = Row[date, Decimal]


def weights_query(user_id: uuid.UUID) -> Select[date, Decimal]:
    query = select(BodyMeasurement.measured_on, BodyMeasurement.weight_kg).where(
        BodyMeasurement.user_id == user_id, BodyMeasurement.weight_kg.is_not(None)
    )
    return typing.cast(Select[date, Decimal], query)


async def weights(session: AsyncSession, user_id: uuid.UUID, first: date, last: date) -> Sequence[WeightRow]:
    query = weights_query(user_id).where(BodyMeasurement.measured_on.between(first, last))
    return (await session.execute(query.order_by(BodyMeasurement.measured_on))).all()


async def latest_weight(session: AsyncSession, user_id: uuid.UUID, on_or_before: date) -> WeightRow | None:
    query = weights_query(user_id).where(BodyMeasurement.measured_on <= on_or_before)
    return (await session.execute(query.order_by(BodyMeasurement.measured_on.desc()).limit(1))).first()


async def muscle_loads(
    session: AsyncSession,
    user_id: uuid.UUID,
    as_of: datetime,
    role_weight: dict[str, float],
    window: timedelta,
) -> Sequence[Row[Any]]:
    """Every muscle (catalogue order) with its group, the end of the latest workout with a done set working it
    (primary or secondary), and its load: done sets x role weight over workouts that ended in `window` before
    `as_of` (progress.json recovery). Workouts ending after `as_of` don't count yet. Only strength exercises
    count: the estimate's load is sets of strength work, so a stretch or a walk would look like a hard set.
    An own exercise loads the muscles the person chose for it."""
    sets = (
        select(
            BLOCK_EXERCISE.label("exercise_id"),
            ENDED_AT.label("ended_at"),
            func.count(WorkoutSet.id).label("done_sets"),
        )
        .join(WorkoutExercise, WorkoutExercise.user_workout_id == UserWorkout.id)
        .join(WorkoutSet, and_(WorkoutSet.workout_exercise_id == WorkoutExercise.id, WorkoutSet.done))
    )
    blocks = (
        join_exercises(sets, WorkoutExercise.exercise_id, WorkoutExercise.user_exercise_id)
        .where(
            UserWorkout.user_id == user_id,
            UserWorkout.started_at <= as_of,
            as_of >= ENDED_AT,
            EXERCISE_TYPE.in_(STRENGTH_TYPES),
        )
        .group_by(WorkoutExercise.id, UserWorkout.started_at, UserWorkout.duration_s)
        .subquery()
    )
    mapping = exercise_muscles(user_id)
    weight = case(*((mapping.c.role == role, value) for role, value in role_weight.items()), else_=0)
    per_muscle = (
        select(
            mapping.c.muscle_id,
            func.max(blocks.c.ended_at).label("last_trained_at"),
            func.coalesce(
                func.sum(blocks.c.done_sets * weight).filter(blocks.c.ended_at >= as_of - window), 0
            ).label("load"),
        )
        .join(blocks, blocks.c.exercise_id == mapping.c.exercise_id)
        .group_by(mapping.c.muscle_id)
        .subquery()
    )
    query = (
        select(
            AnatomicalMuscle.key.label("muscle_id"),
            MuscleGroup.key.label("group_id"),
            per_muscle.c.last_trained_at,
            cast(func.coalesce(per_muscle.c.load, 0), Float).label("load"),
        )
        .join(MuscleGroup, MuscleGroup.id == AnatomicalMuscle.group_id)
        .outerjoin(per_muscle, per_muscle.c.muscle_id == AnatomicalMuscle.id)
        .order_by(MuscleGroup.sort_order, AnatomicalMuscle.key)
    )
    return (await session.execute(query)).all()
