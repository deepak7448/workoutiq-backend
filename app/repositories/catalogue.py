"""Read-only catalogue queries. Lists return a page of rows (fastapi-pagination, limit/offset);
relations are loaded with `selectinload` so a page costs a fixed number of queries, whatever its size."""

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from fastapi_pagination.ext.sqlalchemy import apaginate
from sqlalchemy import ColumnElement, Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import contains_eager, joinedload, selectinload

from app.core.pagination import CataloguePage, CatalogueParams
from app.models.catalogue import (
    STRENGTH_TYPES,
    AnatomicalMuscle,
    Equipment,
    Exercise,
    ExerciseMedia,
    ExerciseMuscle,
    MediaFile,
    MuscleGroup,
    WorkoutCategory,
    exercise_equipment,
)
from app.models.configuration import ConfigKey, Configuration
from app.models.nutrition import MealPlan, NutritionFood
from app.models.programs import WorkoutPlan, WorkoutPlanRoutine
from app.schemas.catalogue import ExerciseFilters, FoodFilters, MuscleFilters, ProgramFilters

# word_similarity above this still finds "bench press" from "bensh press" or "bech" (measured on the seed).
SEARCH_MIN_SIMILARITY = 0.4
SIMILAR_EXERCISES = 6

# The admin's card: every mapped muscle, hidden ones included.
EXERCISE_CARD = (
    selectinload(Exercise.equipment),
    selectinload(Exercise.muscles),
    selectinload(Exercise.media),
)
# A muscle of an archived group is hidden like its group, wherever the public reads name muscles.
LIVE_GROUP_IDS = select(MuscleGroup.id).where(MuscleGroup.archived_at.is_(None))
LIVE_MUSCLE_IDS = select(AnatomicalMuscle.id).where(AnatomicalMuscle.group_id.in_(LIVE_GROUP_IDS))
PUBLIC_EXERCISE_CARD = (
    selectinload(Exercise.equipment),
    selectinload(Exercise.muscles.and_(ExerciseMuscle.muscle_id.in_(LIVE_MUSCLE_IDS))),
    selectinload(Exercise.media),
)


def text_search(q: str, *columns: Any) -> tuple[ColumnElement[bool], ColumnElement[Any]]:
    """`q` as a substring of any column, or close to a word in it (typos), with a rank to sort by.
    Not the indexable `q <% column`: its threshold is a session setting (default 0.6, stricter than ours), and
    the catalogue is small enough that a scan is fast."""
    pattern = f"%{q.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')}%"
    rank = func.greatest(*(func.word_similarity(q, func.coalesce(column, "")) for column in columns))
    found = or_(*(column.ilike(pattern) for column in columns), rank >= SEARCH_MIN_SIMILARITY)
    return found, rank


async def page[T](session: AsyncSession, query: Select[T], params: CatalogueParams) -> CataloguePage[T]:
    """One COUNT and one page query (plus the selectinloads); joined rows are de-duplicated."""
    result: CataloguePage[T] = await apaginate(session, query, params)
    return result


async def catalog_version(session: AsyncSession) -> tuple[int, datetime | None]:
    row = (
        await session.execute(
            select(Configuration.value, Configuration.updated_at).where(
                Configuration.key == ConfigKey.CATALOG_VERSION
            )
        )
    ).first()
    return (int(row.value), row.updated_at) if row else (0, None)


# --- muscles ---


async def muscle_groups(session: AsyncSession) -> Sequence[MuscleGroup]:
    query = (
        select(MuscleGroup)
        .where(MuscleGroup.archived_at.is_(None))
        .order_by(MuscleGroup.sort_order, MuscleGroup.key)
    )
    return (await session.scalars(query)).all()


def muscles_query() -> Select[AnatomicalMuscle]:
    return select(AnatomicalMuscle).options(
        joinedload(AnatomicalMuscle.group), selectinload(AnatomicalMuscle.related)
    )


def live_muscles() -> Select[AnatomicalMuscle]:
    """The public reads: a muscle of an archived group is hidden like its group, also in `related`."""
    return (
        select(AnatomicalMuscle)
        .join(AnatomicalMuscle.group)
        .where(MuscleGroup.archived_at.is_(None))
        .options(
            contains_eager(AnatomicalMuscle.group),
            selectinload(AnatomicalMuscle.related.and_(AnatomicalMuscle.group_id.in_(LIVE_GROUP_IDS))),
        )
    )


async def muscles(
    session: AsyncSession, filters: MuscleFilters, request: CatalogueParams
) -> CataloguePage[AnatomicalMuscle]:
    query = live_muscles()
    order: list[Any] = [AnatomicalMuscle.position, AnatomicalMuscle.key]
    if filters.group:
        query = query.where(MuscleGroup.key == filters.group)
    if filters.view:
        query = query.where(AnatomicalMuscle.views.contains([filters.view]))
    if filters.q:
        found, rank = text_search(filters.q, AnatomicalMuscle.display_name, AnatomicalMuscle.common_name)
        query = query.where(found)
        order.insert(0, rank.desc())
    return await page(session, query.order_by(*order), request)


async def all_muscles(session: AsyncSession) -> Sequence[AnatomicalMuscle]:
    query = live_muscles().order_by(AnatomicalMuscle.position, AnatomicalMuscle.key)
    return (await session.scalars(query)).all()


async def muscle(session: AsyncSession, key: str) -> AnatomicalMuscle | None:
    return await session.scalar(live_muscles().where(AnatomicalMuscle.key == key))


# --- exercises ---


def published_exercises() -> Select[Exercise]:
    return (
        select(Exercise)
        .where(Exercise.status == "published", Exercise.archived_at.is_(None))
        .options(*PUBLIC_EXERCISE_CARD)
    )


def with_muscle(muscle_key: str, *, live_only: bool = False) -> ColumnElement[bool]:
    query = (
        select(ExerciseMuscle.exercise_id)
        .join(AnatomicalMuscle, AnatomicalMuscle.id == ExerciseMuscle.muscle_id)
        .where(AnatomicalMuscle.key == muscle_key)
    )
    if live_only:
        query = query.where(AnatomicalMuscle.group_id.in_(LIVE_GROUP_IDS))
    return Exercise.id.in_(query)


async def exercises(
    session: AsyncSession, filters: ExerciseFilters, request: CatalogueParams
) -> CataloguePage[Exercise]:
    query = published_exercises()
    order: list[Any] = [Exercise.position, Exercise.key]
    if filters.muscle:
        query = query.where(with_muscle(filters.muscle, live_only=True))
    if filters.group:
        in_group = (
            select(ExerciseMuscle.exercise_id)
            .join(AnatomicalMuscle, AnatomicalMuscle.id == ExerciseMuscle.muscle_id)
            .join(MuscleGroup, MuscleGroup.id == AnatomicalMuscle.group_id)
            .where(
                MuscleGroup.key == filters.group,
                MuscleGroup.archived_at.is_(None),
                ExerciseMuscle.role == "primary",
            )
        )
        query = query.where(Exercise.id.in_(in_group))
    if filters.equipment:
        uses = (
            select(exercise_equipment.c.exercise_id)
            .join(Equipment, Equipment.id == exercise_equipment.c.equipment_id)
            .where(Equipment.key == filters.equipment)
        )
        query = query.where(Exercise.id.in_(uses))
    if filters.difficulty:
        query = query.where(Exercise.difficulty == filters.difficulty)
    if filters.category:
        query = query.where(Exercise.category == filters.category)
    if filters.type:
        query = query.where(Exercise.exercise_type == filters.type)
    if filters.q:
        found, rank = text_search(filters.q, Exercise.name)
        query = query.where(found)
        order.insert(0, rank.desc())
    return await page(session, query.order_by(*order), request)


async def muscle_exercises(
    session: AsyncSession, muscle_id: uuid.UUID, role: str | None, request: CatalogueParams
) -> CataloguePage[tuple[Exercise, str]]:
    """The exercises working one muscle, primary first (spec §10)."""
    query = (
        published_exercises()
        .add_columns(ExerciseMuscle.role)
        .join(ExerciseMuscle, ExerciseMuscle.exercise_id == Exercise.id)
        .where(ExerciseMuscle.muscle_id == muscle_id)
        .order_by(ExerciseMuscle.role, Exercise.position, Exercise.key)
    )
    if role:
        query = query.where(ExerciseMuscle.role == role)
    return await page(session, query, request)


async def all_published_exercises(session: AsyncSession) -> Sequence[Exercise]:
    """With each media slot's current file (the snapshot names the video's version)."""
    query = (
        published_exercises()
        .options(selectinload(Exercise.media).selectinload(ExerciseMedia.current_file))
        .order_by(Exercise.position, Exercise.key)
    )
    return (await session.scalars(query)).all()


async def current_video_key(session: AsyncSession, key: str) -> str | None:
    """The storage key of a published exercise's current ready video."""
    query = (
        select(MediaFile.object_key)
        .join(ExerciseMedia, ExerciseMedia.current_file_id == MediaFile.id)
        .join(Exercise, Exercise.id == ExerciseMedia.exercise_id)
        .where(
            Exercise.key == key,
            Exercise.status == "published",
            Exercise.archived_at.is_(None),
            ExerciseMedia.kind == "video",
            ExerciseMedia.status == "ready",
        )
    )
    return await session.scalar(query)


async def exercise(session: AsyncSession, key: str) -> Exercise | None:
    return await session.scalar(published_exercises().where(Exercise.key == key))


async def similar_exercises(session: AsyncSession, row: Exercise) -> Sequence[str]:
    """Other exercises of the same kind (strength, stretching or cardio) sharing the most primary muscles with
    this one."""
    strength = row.exercise_type in STRENGTH_TYPES
    same_kind = STRENGTH_TYPES if strength else (row.exercise_type,)
    mine = select(ExerciseMuscle.muscle_id).where(
        ExerciseMuscle.exercise_id == row.id, ExerciseMuscle.role == "primary"
    )
    shared = func.count().label("shared")
    query = (
        select(Exercise.key)
        .join(ExerciseMuscle, ExerciseMuscle.exercise_id == Exercise.id)
        .where(
            ExerciseMuscle.role == "primary",
            ExerciseMuscle.muscle_id.in_(mine),
            Exercise.id != row.id,
            Exercise.exercise_type.in_(same_kind),
            Exercise.status == "published",
            Exercise.archived_at.is_(None),
        )
        .group_by(Exercise.id)
        .order_by(shared.desc(), Exercise.name)
        .limit(SIMILAR_EXERCISES)
    )
    return (await session.scalars(query)).all()


async def equipment(session: AsyncSession) -> Sequence[Equipment]:
    return (await session.scalars(select(Equipment).order_by(Equipment.position, Equipment.key))).all()


async def workout_categories(session: AsyncSession) -> Sequence[WorkoutCategory]:
    query = select(WorkoutCategory).order_by(WorkoutCategory.position, WorkoutCategory.key)
    return (await session.scalars(query)).all()


# --- programs ---


def published_programs() -> Select[WorkoutPlan]:
    return (
        select(WorkoutPlan)
        .where(
            WorkoutPlan.kind == "program",
            WorkoutPlan.status == "published",
            WorkoutPlan.archived_at.is_(None),
        )
        .options(joinedload(WorkoutPlan.category))
    )


async def programs(
    session: AsyncSession, filters: ProgramFilters, request: CatalogueParams
) -> CataloguePage[WorkoutPlan]:
    query = published_programs()
    if filters.category:
        query = query.join(WorkoutPlan.category).where(WorkoutCategory.key == filters.category)
    if filters.level:
        query = query.where(WorkoutPlan.level == filters.level)
    if filters.access:
        query = query.where(WorkoutPlan.access == filters.access)
    return await page(session, query.order_by(WorkoutPlan.name, WorkoutPlan.key), request)


async def program_access(session: AsyncSession, key: str) -> str | None:
    """`free` / `premium`, or None when there is no such published program."""
    query = published_programs().with_only_columns(WorkoutPlan.access).where(WorkoutPlan.key == key)
    return await session.scalar(query)


async def program_id_and_access(session: AsyncSession, key: str) -> tuple[uuid.UUID, str] | None:
    """A published program's id and access, for the person's active program."""
    query = (
        published_programs()
        .with_only_columns(WorkoutPlan.id, WorkoutPlan.access)
        .where(WorkoutPlan.key == key)
    )
    row = (await session.execute(query)).first()
    return (row.id, row.access) if row else None


async def known_equipment(session: AsyncSession, keys: set[str]) -> set[str]:
    return set(await session.scalars(select(Equipment.key).where(Equipment.key.in_(keys))))


async def program(session: AsyncSession, key: str) -> WorkoutPlan | None:
    query = (
        published_programs()
        .where(WorkoutPlan.key == key)
        .options(
            selectinload(WorkoutPlan.routines).selectinload(WorkoutPlanRoutine.exercises),
            selectinload(WorkoutPlan.schedule),
        )
    )
    return await session.scalar(query)


# --- nutrition ---


def foods_query() -> Select[NutritionFood]:
    return (
        select(NutritionFood)
        .where(NutritionFood.archived_at.is_(None))
        .options(selectinload(NutritionFood.portions))
    )


async def foods(
    session: AsyncSession, filters: FoodFilters, request: CatalogueParams
) -> CataloguePage[NutritionFood]:
    query = foods_query()
    order: list[Any] = [NutritionFood.display_name, NutritionFood.key]
    if filters.diet:
        query = query.where(NutritionFood.diet_tags.contains([filters.diet]))
    if filters.category:
        query = query.where(NutritionFood.category == filters.category)
    if filters.q:
        found, rank = text_search(filters.q, NutritionFood.display_name)
        query = query.where(found)
        # "paneer" is a whole word of "Palak paneer" too: the closest whole name goes first.
        order[:0] = [rank.desc(), func.similarity(filters.q, NutritionFood.display_name).desc()]
    return await page(session, query.order_by(*order), request)


async def food(session: AsyncSession, key: str) -> NutritionFood | None:
    return await session.scalar(foods_query().where(NutritionFood.key == key))


async def meal_plans(session: AsyncSession) -> Sequence[MealPlan]:
    query = select(MealPlan).options(selectinload(MealPlan.items)).order_by(MealPlan.key)
    return (await session.scalars(query)).all()
