"""Workouts, their exercises and sets. Every query is scoped to the owner's `user_id`; a write replaces a
workout's content in a few bulk statements (no per-row round trips)."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from fastapi_pagination.ext.sqlalchemy import apaginate
from sqlalchemy import Boolean, Row, Select, delete, func, literal_column, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.own_refs import own_ref, own_uuid
from app.core.pagination import KeysetPage, KeysetParams
from app.models.catalogue import STRENGTH_TYPES, Exercise
from app.models.workouts import ProgressRecord, UserWorkout, WorkoutExercise, WorkoutSet, workout_history
from app.repositories.own_exercises import EXERCISE_REF, EXERCISE_TYPE, join_exercises, own_ids

SET_FIELDS = ("client_uuid", "kg", "reps", "done", "method", "confidence", "corrected", "auto_reps")
# 12 parameters a row: 2,000 rows stay well under the driver's 32,767-parameter limit, so the biggest workout
# (60 x 100 sets) takes three statements.
SETS_PER_STATEMENT = 2000


@dataclass(frozen=True)
class ExerciseRef:
    """A catalogue exercise or one of the person's own: exactly one is set (CHECK one_exercise)."""

    exercise_id: uuid.UUID | None = None
    user_exercise_id: uuid.UUID | None = None


@dataclass(frozen=True)
class Block:
    """One exercise of a workout with its sets (each a dict of SET_FIELDS), in order, and its superset."""

    exercise: ExerciseRef
    sets: list[dict[str, Any]]
    superset: int | None = None


async def exercise_refs(
    session: AsyncSession, user_id: uuid.UUID, refs: set[str], workout: bool = False
) -> dict[str, ExerciseRef]:
    """The exercises the person may use, by the apps' id: their own ones (`custom:<uuid>`; deleted ones too,
    held until the commit) and catalogue ones (`catalogue_refs`). Unknown ids are left out."""
    found: dict[str, ExerciseRef] = {}
    own = {client_uuid for ref in refs if (client_uuid := own_uuid(ref))}
    if own:
        ids = await own_ids(session, user_id, own)
        found = {own_ref(client_uuid): ExerciseRef(user_exercise_id=id_) for client_uuid, id_ in ids.items()}
    keys = {ref for ref in refs if own_uuid(ref) is None}
    if keys:
        found |= await catalogue_refs(session, user_id, keys, workout)
    return found


async def catalogue_refs(
    session: AsyncSession, user_id: uuid.UUID, keys: set[str], workout: bool
) -> dict[str, ExerciseRef]:
    """Published exercises, archived included. For a `workout` also any archived one and any the person
    logged before, so an old workout still syncs after staff unpublish or delete its exercise (user decision
    2026-12-11)."""
    usable = Exercise.status == "published"
    if workout:
        logged = (
            select(WorkoutExercise.id)
            .join(UserWorkout, UserWorkout.id == WorkoutExercise.user_workout_id)
            .where(WorkoutExercise.exercise_id == Exercise.id, UserWorkout.user_id == user_id)
            .exists()
        )
        usable = or_(usable, Exercise.archived_at.is_not(None), logged)
    query = select(Exercise.key, Exercise.id).where(Exercise.key.in_(keys), usable)
    return {key: ExerciseRef(exercise_id=exercise_id) for key, exercise_id in await session.execute(query)}


async def upsert_workout(
    session: AsyncSession, user_id: uuid.UUID, values: dict[str, Any]
) -> tuple[uuid.UUID, datetime, bool]:
    """Create or replace by (user_id, client_uuid). Returns (id, received_at, created). The row stays locked
    until commit, so a second upload of the same workout waits for this one."""
    insert_row = insert(UserWorkout).values(user_id=user_id, **values)
    query = insert_row.on_conflict_do_update(
        index_elements=["user_id", "client_uuid"],
        set_={**values, "received_at": func.now(), "updated_at": func.now()},
    ).returning(UserWorkout.id, UserWorkout.received_at, literal_column("xmax = 0", Boolean))
    workout_id, received_at, created = (await session.execute(query)).one()
    return workout_id, received_at, created


async def replace_content(session: AsyncSession, workout_id: uuid.UUID, blocks: Sequence[Block]) -> None:
    """Makes the workout hold exactly `blocks`: exercises by position, sets by client_uuid (updated, inserted,
    and the missing ones deleted)."""
    block_ids = await upsert_blocks(session, workout_id, blocks)
    rows = [
        {
            "user_workout_id": workout_id,
            "workout_exercise_id": block_id,
            "position": position,
            **values,
        }
        for block_id, block in zip(block_ids, blocks, strict=True)
        for position, values in enumerate(block.sets, start=1)
    ]
    kept = [row["client_uuid"] for row in rows if row["client_uuid"] is not None]
    # Sets without a client_uuid (skipped ones) can't be matched, so they are replaced every time.
    await session.execute(
        delete(WorkoutSet).where(
            WorkoutSet.user_workout_id == workout_id,
            or_(WorkoutSet.client_uuid.is_(None), WorkoutSet.client_uuid.not_in(kept)),
        )
    )
    await upsert_sets(session, rows)
    # Last, so a set moving out of a dropped exercise was already moved, not cascaded away.
    await session.execute(
        delete(WorkoutExercise).where(
            WorkoutExercise.user_workout_id == workout_id, WorkoutExercise.position >= len(blocks)
        )
    )


async def upsert_blocks(
    session: AsyncSession, workout_id: uuid.UUID, blocks: Sequence[Block]
) -> list[uuid.UUID]:
    """The exercises (not their sets) in one statement; returns the block ids by position."""
    if not blocks:
        return []
    rows = [
        {
            "user_workout_id": workout_id,
            "exercise_id": block.exercise.exercise_id,
            "user_exercise_id": block.exercise.user_exercise_id,
            "position": position,
            "superset": block.superset,
        }
        for position, block in enumerate(blocks)
    ]
    new = insert(WorkoutExercise).values(rows)
    query = new.on_conflict_do_update(
        index_elements=["user_workout_id", "position"],
        set_={
            "exercise_id": new.excluded.exercise_id,
            "user_exercise_id": new.excluded.user_exercise_id,
            "superset": new.excluded.superset,
            "updated_at": func.now(),
        },
    ).returning(WorkoutExercise.position, WorkoutExercise.id)
    ids = {position: block_id for position, block_id in await session.execute(query)}
    return [ids[position] for position in range(len(blocks))]


async def upsert_sets(session: AsyncSession, rows: list[dict[str, Any]]) -> None:
    """One multi-row statement per SETS_PER_STATEMENT rows."""
    changed = ("workout_exercise_id", "position", *SET_FIELDS)
    for start in range(0, len(rows), SETS_PER_STATEMENT):
        new = insert(WorkoutSet).values(rows[start : start + SETS_PER_STATEMENT])
        # A NULL client_uuid never conflicts, so skipped sets are plain inserts.
        query = new.on_conflict_do_update(
            index_elements=["user_workout_id", "client_uuid"],
            set_={**{name: new.excluded[name] for name in changed}, "updated_at": func.now()},
        )
        await session.execute(query)


async def set_ids(session: AsyncSession, workout_id: uuid.UUID) -> list[tuple[uuid.UUID | None, uuid.UUID]]:
    """(client_uuid, id) of every set, in workout order (exercise, then set), the order the phone sends."""
    query = (
        select(WorkoutSet.client_uuid, WorkoutSet.id)
        .join(WorkoutExercise, WorkoutExercise.id == WorkoutSet.workout_exercise_id)
        .where(WorkoutSet.user_workout_id == workout_id)
        .order_by(WorkoutExercise.position, WorkoutSet.position)
    )
    return [(client_uuid, set_id) for client_uuid, set_id in await session.execute(query)]


async def workout_for_update(
    session: AsyncSession, user_id: uuid.UUID, client_uuid: uuid.UUID
) -> UserWorkout | None:
    query = (
        select(UserWorkout)
        .where(UserWorkout.user_id == user_id, UserWorkout.client_uuid == client_uuid)
        .with_for_update()
    )
    return await session.scalar(query)


async def blocks_of(session: AsyncSession, workout_id: uuid.UUID) -> list[Block]:
    """The workout's exercises by position, without their sets."""
    query = (
        select(WorkoutExercise.exercise_id, WorkoutExercise.user_exercise_id, WorkoutExercise.superset)
        .where(WorkoutExercise.user_workout_id == workout_id)
        .order_by(WorkoutExercise.position)
    )
    return [
        Block(ExerciseRef(exercise_id, user_exercise_id), [], superset)
        for exercise_id, user_exercise_id, superset in await session.execute(query)
    ]


async def get_workout(
    session: AsyncSession, user_id: uuid.UUID, client_uuid: uuid.UUID
) -> UserWorkout | None:
    query = select(UserWorkout).where(UserWorkout.user_id == user_id, UserWorkout.client_uuid == client_uuid)
    return await session.scalar(query)


async def content_of(
    session: AsyncSession, user_id: uuid.UUID, workout_ids: Sequence[uuid.UUID]
) -> Sequence[Row[Any]]:
    """Every exercise (the apps' id, position) of these workouts with its sets in order, in one query; an
    exercise without sets comes once with NULL set columns. Rows of one workout come together."""
    query = select(
        WorkoutExercise.user_workout_id.label("workout_id"),
        WorkoutExercise.position.label("exercise_position"),
        WorkoutExercise.superset,
        EXERCISE_REF.label("exercise_key"),
        WorkoutSet.id.label("set_id"),
        *(getattr(WorkoutSet, name) for name in SET_FIELDS),
    ).join(UserWorkout, UserWorkout.id == WorkoutExercise.user_workout_id)
    query = (
        join_exercises(query, WorkoutExercise.exercise_id, WorkoutExercise.user_exercise_id)
        .outerjoin(WorkoutSet, WorkoutSet.workout_exercise_id == WorkoutExercise.id)
        .where(UserWorkout.user_id == user_id, UserWorkout.id.in_(workout_ids))
        .order_by(WorkoutExercise.user_workout_id, WorkoutExercise.position, WorkoutSet.position)
    )
    return (await session.execute(query)).all()


async def set_counts(
    session: AsyncSession, user_id: uuid.UUID, workout_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, int]:
    """Only the workouts that have sets."""
    query = (
        select(WorkoutSet.user_workout_id, func.count())
        .join(UserWorkout, UserWorkout.id == WorkoutSet.user_workout_id)
        .where(UserWorkout.user_id == user_id, UserWorkout.id.in_(workout_ids))
        .group_by(WorkoutSet.user_workout_id)
    )
    return {workout_id: count for workout_id, count in (await session.execute(query)).all()}


async def delete_workout(session: AsyncSession, user_id: uuid.UUID, client_uuid: uuid.UUID) -> bool:
    """Its exercises, sets and records go with it (cascade). False when it wasn't there."""
    query = (
        delete(UserWorkout)
        .where(UserWorkout.user_id == user_id, UserWorkout.client_uuid == client_uuid)
        .returning(UserWorkout.id)
    )
    return (await session.scalar(query)) is not None


async def clear_auto_reps(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Only the automatic counts; kg, reps, method, confidence and corrected stay (sync_privacy.json)."""
    own_workouts = select(UserWorkout.id).where(UserWorkout.user_id == user_id)
    await session.execute(
        update(WorkoutSet)
        .where(WorkoutSet.user_workout_id.in_(own_workouts), WorkoutSet.auto_reps.is_not(None))
        .values(auto_reps=None, updated_at=func.now())
    )


def newest_first(
    query: Select[Any], source: Any, start: datetime | None, end: datetime | None
) -> Select[Any]:
    """History's range (`end` exclusive) and order, so both kinds of page share one cursor."""
    if start:
        query = query.where(source.started_at >= start)
    if end:
        query = query.where(source.started_at < end)
    return query.order_by(source.started_at.desc(), source.id.desc())


async def history(
    session: AsyncSession,
    user_id: uuid.UUID,
    params: KeysetParams,
    start: datetime | None,
    end: datetime | None,
) -> KeysetPage[Row[Any]]:
    """Newest first, keyset-paged on (started_at, id): no OFFSET and no COUNT."""
    view = workout_history.c
    query = select(workout_history).where(view.user_id == user_id)
    page: KeysetPage[Row[Any]] = await apaginate(session, newest_first(query, view, start, end), params)
    return page


async def logged_page(
    session: AsyncSession,
    user_id: uuid.UUID,
    params: KeysetParams,
    start: datetime | None,
    end: datetime | None,
) -> KeysetPage[UserWorkout]:
    """Like `history`, only the workouts logged in the app (no imports), as rows."""
    query = select(UserWorkout).where(UserWorkout.user_id == user_id)
    page: KeysetPage[UserWorkout] = await apaginate(
        session, newest_first(query, UserWorkout, start, end), params
    )
    return page


# --- personal records ---


@dataclass(frozen=True)
class DoneSet:
    workout_id: uuid.UUID
    started_at: datetime
    exercise_position: int
    exercise_id: uuid.UUID | None
    user_exercise_id: uuid.UUID | None
    set_id: uuid.UUID
    kg: Decimal
    reps: int


async def strength_sets(session: AsyncSession, user_id: uuid.UUID) -> list[DoneSet]:
    """The person's done sets of strength exercises, catalogue and own, in session order
    (oldest first), then exercise and set order."""
    query = (
        select(
            UserWorkout.id,
            UserWorkout.started_at,
            WorkoutExercise.position,
            WorkoutExercise.exercise_id,
            WorkoutExercise.user_exercise_id,
            WorkoutSet.id,
            WorkoutSet.kg,
            WorkoutSet.reps,
        )
        .join(WorkoutExercise, WorkoutExercise.user_workout_id == UserWorkout.id)
        .join(WorkoutSet, WorkoutSet.workout_exercise_id == WorkoutExercise.id)
    )
    query = (
        join_exercises(query, WorkoutExercise.exercise_id, WorkoutExercise.user_exercise_id)
        .where(
            UserWorkout.user_id == user_id,
            WorkoutSet.done,
            EXERCISE_TYPE.in_(STRENGTH_TYPES),
        )
        .order_by(UserWorkout.started_at, UserWorkout.id, WorkoutExercise.position, WorkoutSet.position)
    )
    # reps is typed optional, but a done set always has it (CHECK reps_when_done).
    return [DoneSet(*row) for row in (await session.execute(query)).all()]  # type: ignore[arg-type]


async def lock_progress(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Rebuilds for one person run one at a time (until commit), so the last one sees the latest workouts."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"progress:{user_id}"}
    )


async def replace_progress_records(
    session: AsyncSession, user_id: uuid.UUID, records: Sequence[dict[str, Any]]
) -> None:
    await session.execute(delete(ProgressRecord).where(ProgressRecord.user_id == user_id))
    if records:
        await session.execute(insert(ProgressRecord), [{"user_id": user_id, **record} for record in records])
