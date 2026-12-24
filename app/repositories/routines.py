"""Custom routines (a `workout_plans` row of kind `custom_routine` with one routine) and favourite exercises.
Every query is scoped to the owner."""

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import Boolean, delete, func, literal_column, select, text, union_all
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.catalogue import Exercise
from app.models.programs import (
    FavoriteExercise,
    WorkoutPlan,
    WorkoutPlanExercise,
    WorkoutPlanRoutine,
    WorkoutPlanSchedule,
)
from app.repositories.own_exercises import favorites_query


def owned(user_id: uuid.UUID, client_id: str | None = None) -> list[Any]:
    conditions = [WorkoutPlan.owner_user_id == user_id, WorkoutPlan.kind == "custom_routine"]
    if client_id is not None:
        conditions.append(WorkoutPlan.client_id == client_id)
    return conditions


async def lock_routines(session: AsyncSession, user_id: uuid.UUID) -> None:
    """The person's routine writes run one at a time (until commit), so two creates can't both pass the
    count."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"routines:{user_id}"}
    )


async def routine_count(session: AsyncSession, user_id: uuid.UUID) -> int:
    query = select(func.count()).select_from(WorkoutPlan).where(*owned(user_id))
    return int(await session.scalar(query) or 0)


async def upsert_routine(
    session: AsyncSession, user_id: uuid.UUID, client_id: str, values: dict[str, Any]
) -> tuple[uuid.UUID, bool]:
    """Create or replace the plan row by (owner, client_id). Returns (id, created)."""
    new = insert(WorkoutPlan).values(
        kind="custom_routine", status="published", owner_user_id=user_id, client_id=client_id, **values
    )
    query = new.on_conflict_do_update(
        index_elements=["owner_user_id", "client_id"],
        index_where=text("owner_user_id IS NOT NULL"),
        set_={**values, "updated_at": func.now()},
    ).returning(WorkoutPlan.id, literal_column("xmax = 0", Boolean))
    plan_id, created = (await session.execute(query)).one()
    return plan_id, created


async def replace_content(
    session: AsyncSession,
    plan_id: uuid.UUID,
    routine: dict[str, Any],
    exercises: list[dict[str, Any]],
    days: Sequence[str],
) -> None:
    """The plan's one routine, its exercises and its weekdays, replaced whole (a routine is small)."""
    # Its exercises and schedule rows go with it (cascade).
    await session.execute(delete(WorkoutPlanRoutine).where(WorkoutPlanRoutine.plan_id == plan_id))
    routine_id = await session.scalar(
        insert(WorkoutPlanRoutine)
        .values(plan_id=plan_id, position=0, **routine)
        .returning(WorkoutPlanRoutine.id)
    )
    rows = [{"routine_id": routine_id, "position": i, **row} for i, row in enumerate(exercises)]
    await session.execute(insert(WorkoutPlanExercise).values(rows))
    if days:
        schedule = [{"plan_id": plan_id, "weekday": day, "routine_id": routine_id} for day in days]
        await session.execute(insert(WorkoutPlanSchedule).values(schedule))


async def routines(
    session: AsyncSession, user_id: uuid.UUID, client_id: str | None = None
) -> list[WorkoutPlan]:
    """With routine, exercises (and their keys) and schedule, in three queries whatever the count."""
    query = (
        select(WorkoutPlan)
        .where(*owned(user_id, client_id))
        .options(
            selectinload(WorkoutPlan.routines).selectinload(WorkoutPlanRoutine.exercises),
            selectinload(WorkoutPlan.schedule),
        )
        .order_by(WorkoutPlan.created_at.desc(), WorkoutPlan.id.desc())  # newest first (API.md §7)
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(query)).all())


async def delete_routine(session: AsyncSession, user_id: uuid.UUID, client_id: str) -> None:
    await session.execute(delete(WorkoutPlan).where(*owned(user_id, client_id)))


# --- favourites ---


async def favorite_keys(session: AsyncSession, user_id: uuid.UUID) -> list[str]:
    """Catalogue and own favourites by the apps' id, newest first."""
    catalogue = (
        select(FavoriteExercise.created_at.label("since"), Exercise.key.label("id"))
        .join(Exercise, Exercise.id == FavoriteExercise.exercise_id)
        .where(FavoriteExercise.user_id == user_id)
    )
    both = union_all(catalogue, favorites_query(user_id)).subquery()
    query = select(both.c.id).order_by(both.c.since.desc(), both.c.id)
    return list((await session.scalars(query)).all())


async def add_favorite(session: AsyncSession, user_id: uuid.UUID, exercise_id: uuid.UUID) -> None:
    new = insert(FavoriteExercise).values(user_id=user_id, exercise_id=exercise_id)
    await session.execute(new.on_conflict_do_nothing())


async def remove_favorite(session: AsyncSession, user_id: uuid.UUID, exercise_key: str) -> None:
    exercise = select(Exercise.id).where(Exercise.key == exercise_key).scalar_subquery()
    await session.execute(
        delete(FavoriteExercise).where(
            FavoriteExercise.user_id == user_id, FavoriteExercise.exercise_id == exercise
        )
    )
