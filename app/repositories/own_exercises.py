"""A person's own exercises (API.md §7a), and the pieces the workout queries use to read a block that names a
catalogue exercise or an own one. Every query on own exercises is scoped to the owner."""

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    ColumnElement,
    Select,
    Subquery,
    Text,
    cast,
    delete,
    func,
    literal,
    literal_column,
    select,
    text,
    union_all,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.own_refs import OWN_PREFIX
from app.models.catalogue import AnatomicalMuscle, Equipment, Exercise, ExerciseMuscle
from app.models.programs import WorkoutPlanExercise
from app.models.workouts import UserExercise, UserExerciseMuscle, WorkoutExercise

INSERTED = literal_column("xmax = 0", Boolean)
OWN_REF = literal(OWN_PREFIX, Text) + cast(UserExercise.client_uuid, Text)

# --- reading blocks, routine rows and records that name either kind ---

# With `join_exercises`: the id the apps use, and the type that decides what counts as strength.
EXERCISE_REF = func.coalesce(Exercise.key, OWN_REF)
EXERCISE_TYPE = func.coalesce(Exercise.exercise_type, UserExercise.exercise_type)
# A block's exercise as one id: catalogue and own ids are all random UUIDs, so they never clash.
BLOCK_EXERCISE = func.coalesce(WorkoutExercise.exercise_id, WorkoutExercise.user_exercise_id)


def join_exercises[*T](query: Select[*T], exercise_id: Any, user_exercise_id: Any) -> Select[*T]:
    """Outer-joins the catalogue exercise and the own exercise a row names (one of them is NULL)."""
    return query.outerjoin(Exercise, Exercise.id == exercise_id).outerjoin(
        UserExercise, UserExercise.id == user_exercise_id
    )


def exercise_muscles(user_id: uuid.UUID) -> Subquery:
    """(exercise_id, muscle_id, role) of every catalogue exercise and of this person's own ones; join it on
    `BLOCK_EXERCISE`."""
    own = (
        select(UserExerciseMuscle.user_exercise_id, UserExerciseMuscle.muscle_id, UserExerciseMuscle.role)
        .join(UserExercise, UserExercise.id == UserExerciseMuscle.user_exercise_id)
        .where(UserExercise.user_id == user_id)
    )
    catalogue = select(ExerciseMuscle.exercise_id, ExerciseMuscle.muscle_id, ExerciseMuscle.role)
    return union_all(catalogue, own).subquery()


async def own_ids(
    session: AsyncSession, user_id: uuid.UUID, client_uuids: set[uuid.UUID]
) -> dict[uuid.UUID, uuid.UUID]:
    """client_uuid → id of the person's own exercises, deleted ones included. Held FOR KEY SHARE until the
    commit, so a delete waits for the workout or routine being saved with them (see `delete_own`)."""
    query = (
        select(UserExercise.client_uuid, UserExercise.id)
        .where(UserExercise.user_id == user_id, UserExercise.client_uuid.in_(client_uuids))
        .with_for_update(key_share=True, read=True)
    )
    return {client_uuid: exercise_id for client_uuid, exercise_id in await session.execute(query)}


# --- the person's own exercises ---


async def lock_own_exercises(session: AsyncSession, user_id: uuid.UUID) -> None:
    """The person's saves run one at a time (until commit), so two new ones can't both pass the cap."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"own_exercises:{user_id}"}
    )


async def is_live(session: AsyncSession, user_id: uuid.UUID, client_uuid: uuid.UUID) -> bool:
    """Saved and not deleted."""
    query = select(UserExercise.id).where(
        UserExercise.user_id == user_id,
        UserExercise.client_uuid == client_uuid,
        UserExercise.deleted_at.is_(None),
    )
    return await session.scalar(query) is not None


async def live_count(session: AsyncSession, user_id: uuid.UUID) -> int:
    query = select(func.count()).where(UserExercise.user_id == user_id, UserExercise.deleted_at.is_(None))
    return int(await session.scalar(query) or 0)


async def catalogue_ids(
    session: AsyncSession, model: type[Equipment] | type[AnatomicalMuscle], keys: set[str]
) -> dict[str, uuid.UUID]:
    """Key → id of equipment or muscles."""
    query = select(model.key, model.id).where(model.key.in_(keys))
    return {key: row_id for key, row_id in await session.execute(query)}


async def save(
    session: AsyncSession, user_id: uuid.UUID, client_uuid: uuid.UUID, values: dict[str, Any]
) -> tuple[uuid.UUID, bool]:
    """Create or replace by (user_id, client_uuid); a deleted one comes back. Returns (id, created)."""
    new = insert(UserExercise).values(user_id=user_id, client_uuid=client_uuid, **values)
    query = new.on_conflict_do_update(
        index_elements=["user_id", "client_uuid"],
        set_={**values, "deleted_at": None, "updated_at": func.now()},
    ).returning(UserExercise.id, INSERTED)
    exercise_id, created = (await session.execute(query)).one()
    return exercise_id, created


async def replace_muscles(
    session: AsyncSession, exercise_id: uuid.UUID, muscles: Sequence[tuple[uuid.UUID, str]]
) -> None:
    """`muscles` = [(muscle id, role)], the primary first."""
    await session.execute(
        delete(UserExerciseMuscle).where(UserExerciseMuscle.user_exercise_id == exercise_id)
    )
    rows = [
        {"user_exercise_id": exercise_id, "muscle_id": muscle_id, "role": role, "position": position}
        for position, (muscle_id, role) in enumerate(muscles)
    ]
    await session.execute(insert(UserExerciseMuscle).values(rows))


def own_exercises_query(user_id: uuid.UUID) -> Select[UserExercise]:
    return (
        select(UserExercise)
        .where(UserExercise.user_id == user_id)
        .options(selectinload(UserExercise.equipment), selectinload(UserExercise.muscles))
        .execution_options(populate_existing=True)
    )


async def own_exercises(session: AsyncSession, user_id: uuid.UUID) -> Sequence[UserExercise]:
    """Deleted ones a workout or routine still names included; oldest first."""
    query = own_exercises_query(user_id).order_by(UserExercise.created_at, UserExercise.id)
    return (await session.scalars(query)).all()


async def own_exercise(session: AsyncSession, user_id: uuid.UUID, client_uuid: uuid.UUID) -> UserExercise:
    """One that is there (just saved)."""
    query = own_exercises_query(user_id).where(UserExercise.client_uuid == client_uuid)
    return (await session.scalars(query)).one()


def in_use(exercise_id: Any) -> ColumnElement[bool]:
    """A workout or a routine names it."""
    blocks = select(WorkoutExercise.id).where(WorkoutExercise.user_exercise_id == exercise_id)
    routines = select(WorkoutPlanExercise.id).where(WorkoutPlanExercise.user_exercise_id == exercise_id)
    return blocks.exists() | routines.exists()


async def delete_own(session: AsyncSession, user_id: uuid.UUID, client_uuid: uuid.UUID) -> None:
    """Gone, or only marked deleted while a workout or routine still names it. The row is locked first, so a
    workout or routine being saved with it is committed before the check sees it."""
    query = (
        select(UserExercise.id)
        .where(UserExercise.user_id == user_id, UserExercise.client_uuid == client_uuid)
        .with_for_update()
    )
    exercise_id = await session.scalar(query)
    if exercise_id is None:
        return
    if await session.scalar(select(in_use(exercise_id))):
        hide = update(UserExercise).where(UserExercise.id == exercise_id)
        await session.execute(hide.values(deleted_at=func.now(), favorited_at=None, updated_at=func.now()))
    else:
        await session.execute(delete(UserExercise).where(UserExercise.id == exercise_id))


async def unused_deleted(session: AsyncSession, limit: int) -> list[uuid.UUID]:
    """For the nightly purge: deleted own exercises nothing names any more. Rows a save holds are skipped."""
    found = (
        select(UserExercise.id)
        .where(UserExercise.deleted_at.is_not(None), ~in_use(UserExercise.id))
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    query = delete(UserExercise).where(UserExercise.id.in_(found)).returning(UserExercise.id)
    return list(await session.scalars(query))


# --- favourites ---


async def set_favorite(
    session: AsyncSession, user_id: uuid.UUID, client_uuid: uuid.UUID, favorite: bool
) -> bool:
    """False when the person has no such exercise (a deleted one can't become a favourite)."""
    when = func.coalesce(UserExercise.favorited_at, func.now()) if favorite else None
    query = (
        update(UserExercise)
        .where(
            UserExercise.user_id == user_id,
            UserExercise.client_uuid == client_uuid,
            UserExercise.deleted_at.is_(None),
        )
        .values(favorited_at=when)
        .returning(UserExercise.id)
    )
    return await session.scalar(query) is not None


def favorites_query(user_id: uuid.UUID) -> Select[datetime | None, str]:
    """(favorited_at, id) of the person's own favourites, to merge with the catalogue's."""
    return select(UserExercise.favorited_at, OWN_REF).where(
        UserExercise.user_id == user_id, UserExercise.favorited_at.is_not(None)
    )
