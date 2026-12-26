"""Admin reads and writes of the catalogue: exercises and their muscles, muscles and groups, programs, foods
and featured slots. The admin sees drafts too; archived rows are gone from its lists."""

import uuid
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any, get_args

from sqlalchemy import (
    ColumnElement,
    Integer,
    Row,
    Select,
    case,
    cast,
    delete,
    exists,
    func,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from app.core.pagination import AdminPage
from app.models.catalogue import (
    AnatomicalMuscle,
    Equipment,
    Exercise,
    ExerciseMedia,
    ExerciseMuscle,
    FeaturedItem,
    MuscleGroup,
    WorkoutCategory,
    exercise_equipment,
    muscle_related,
)
from app.models.configuration import ConfigKey, Configuration
from app.models.nutrition import FoodPortion, MealPlanItem, NutritionFood, UserMeal
from app.models.programs import WorkoutPlan, WorkoutPlanExercise, WorkoutPlanRoutine, WorkoutPlanSchedule
from app.repositories.admin_lists import NEVER, count, offset_page, ordered
from app.repositories.catalogue import (
    EXERCISE_CARD,
    foods_query,
    muscles_query,
    with_muscle,
)
from app.schemas.admin_content import (
    ExerciseFilters,
    ExerciseList,
    FeaturedList,
    FoodList,
    MuscleList,
    ProgramList,
)
from app.schemas.catalogue import Difficulty

# Audit target types whose ids are catalogue keys, with the column that names them.
NAMED_KEYS: dict[str, tuple[Any, Any]] = {
    "exercise": (Exercise.key, Exercise.name),
    "media": (Exercise.key, Exercise.name),  # an exercise's media slots
    "food": (NutritionFood.key, NutritionFood.display_name),
    "program": (WorkoutPlan.key, WorkoutPlan.name),
    "muscle": (AnatomicalMuscle.key, AnatomicalMuscle.display_name),
    "muscle_group": (MuscleGroup.key, MuscleGroup.display_name),
}
# The featured slot that shows each kind of item.
SLOT_OF = {"exercise": "explore_exercise", "program": "home_program", "food": "nutrition_food"}
# A featured slot's item, by slot.
SLOT_ITEMS: dict[str, tuple[Any, Any]] = {
    "home_program": (WorkoutPlan.key, WorkoutPlan.name),
    "explore_exercise": (Exercise.key, Exercise.name),
    "nutrition_food": (NutritionFood.key, NutritionFood.display_name),
}


async def names_by_key(session: AsyncSession, kind: str, keys: set[str]) -> dict[str, str]:
    """Display names of catalogue rows of one kind, in one query."""
    if not keys or kind not in NAMED_KEYS:
        return {}
    key, name = NAMED_KEYS[kind]
    rows = await session.execute(select(key, name).where(key.in_(keys)))
    return {row_key: row_name for row_key, row_name in rows}


async def featured_names(session: AsyncSession, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    """The featured item's name for each featured entry (one query per slot present)."""
    if not ids:
        return {}
    query = select(FeaturedItem.id, FeaturedItem.slot, FeaturedItem.item_key).where(FeaturedItem.id.in_(ids))
    entries = (await session.execute(query)).all()
    out: dict[uuid.UUID, str] = {}
    for slot, (key, name) in SLOT_ITEMS.items():
        in_slot = [entry for entry in entries if entry.slot == slot]
        if not in_slot:
            continue
        rows = await session.execute(select(key, name).where(key.in_({entry.item_key for entry in in_slot})))
        found = {row_key: row_name for row_key, row_name in rows}
        out |= {entry.id: found.get(entry.item_key, entry.item_key) for entry in in_slot}
    return out


async def premium_programs(session: AsyncSession) -> Sequence[tuple[str, str]]:
    """(key, name) of the Premium programs the admin lists (drafts too)."""
    query = (
        select(WorkoutPlan.key, WorkoutPlan.name)
        .where(WorkoutPlan.kind == "program", WorkoutPlan.access == "premium")
        .where(WorkoutPlan.archived_at.is_(None))
        .order_by(WorkoutPlan.name)
    )
    return [(key or "", name) for key, name in await session.execute(query)]


async def exercise_categories(session: AsyncSession) -> Sequence[str]:
    query = (
        select(Exercise.category).where(Exercise.archived_at.is_(None)).distinct().order_by(Exercise.category)
    )
    return (await session.scalars(query)).all()


async def food_categories(session: AsyncSession) -> Sequence[str]:
    query = (
        select(NutritionFood.category)
        .where(NutritionFood.archived_at.is_(None))
        .distinct()
        .order_by(NutritionFood.category)
    )
    return (await session.scalars(query)).all()


async def lock(session: AsyncSession, name: str) -> None:
    """Until commit, serialises admin writes that check something before writing it (a slot's free dates, a
    unique name, slug or key), so two at once can't both pass the check."""
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": name})


async def lock_timeout(session: AsyncSession, wait: timedelta) -> None:
    """For this transaction: a lock not had within `wait` fails the statement (`lock_failed`) instead of
    waiting on."""
    milliseconds = f"{wait // timedelta(milliseconds=1)}ms"
    await session.execute(text("SELECT set_config('lock_timeout', :wait, true)"), {"wait": milliseconds})


def lock_failed(error: DBAPIError) -> bool:
    """Postgres gave up on a lock: lock_timeout (55P03), or two writers waited for each other (40P01)."""
    return getattr(error.orig, "sqlstate", None) in ("55P03", "40P01")


async def bump_catalog_version(session: AsyncSession) -> None:
    """Phones and caches see the change: the catalogue's ETags follow this number (one statement, like the
    seed's, so two writers never write the same number)."""
    statement = (
        insert(Configuration)
        .values(key=ConfigKey.CATALOG_VERSION, value=1)
        .on_conflict_do_update(
            index_elements=["key"],
            set_={"value": func.to_jsonb(cast(Configuration.value, Integer) + 1), "updated_at": func.now()},
        )
    )
    await session.execute(statement)


def live_or_scheduled(today: date) -> Any:
    """A featured entry that hasn't ended (it blocks deleting or drafting its item)."""
    return FeaturedItem.end_on >= today


async def featured_use(session: AsyncSession, slot: str, item_key: str, today: date) -> FeaturedItem | None:
    query = (
        select(FeaturedItem)
        .where(FeaturedItem.slot == slot, FeaturedItem.item_key == item_key, live_or_scheduled(today))
        .order_by(FeaturedItem.start_on)
        .limit(1)
    )
    return await session.scalar(query)


# --- exercises ---


def admin_exercises() -> Select[Exercise]:
    """Drafts and published, never archived ones. Read fresh: an admin write answers with the saved row."""
    return (
        select(Exercise)
        .where(Exercise.archived_at.is_(None))
        .options(*EXERCISE_CARD)
        .execution_options(populate_existing=True)
    )


EXERCISE_SORTS: dict[str, Any] = {
    "name": Exercise.name,
    "category": Exercise.category,
    "difficulty": Exercise.difficulty,
    "status": Exercise.status,
    "updated": func.coalesce(Exercise.admin_edited_at, NEVER),
}


def exercise_matches(q: str) -> ColumnElement[bool]:
    """The Exercises list's `q` (and the top bar's search): part of the name, any case."""
    return Exercise.name.icontains(q, autoescape=True)


def filtered_exercises(params: ExerciseFilters) -> Select[Exercise]:
    """The Exercises screen's query, in its order (its list and its CSV export)."""
    query = admin_exercises()
    if params.q:
        query = query.where(exercise_matches(params.q))
    if params.category:
        query = query.where(Exercise.category == params.category)
    if params.equipment:
        uses = (
            select(exercise_equipment.c.exercise_id)
            .join(Equipment, Equipment.id == exercise_equipment.c.equipment_id)
            .where(Equipment.key == params.equipment)
        )
        query = query.where(Exercise.id.in_(uses))
    if params.difficulty:
        query = query.where(Exercise.difficulty == params.difficulty)
    if params.type:
        query = query.where(Exercise.exercise_type == params.type)
    if params.status:
        query = query.where(Exercise.status == params.status)
    if params.muscle:
        query = query.where(with_muscle(params.muscle))
    return query


def exercise_order(params: ExerciseFilters) -> list[Any]:
    return ordered(EXERCISE_SORTS[params.sort], Exercise.id, params.order == "desc")


async def exercises(session: AsyncSession, params: ExerciseList) -> AdminPage[Exercise]:
    return await offset_page(session, filtered_exercises(params), exercise_order(params), params)


async def exercises_for_export(
    session: AsyncSession, params: ExerciseFilters, limit: int
) -> tuple[int, Sequence[Exercise]]:
    """How many match, and every one of them while there are at most `limit` (else none)."""
    query = filtered_exercises(params)
    total = await count(session, query)
    if total > limit:
        return total, []
    return total, (await session.scalars(query.order_by(*exercise_order(params)))).all()


async def exercise(session: AsyncSession, key: str, lock: bool = False) -> Exercise | None:
    query = admin_exercises().where(Exercise.key == key)
    if lock:
        query = query.with_for_update(of=Exercise)
    return await session.scalar(query)


async def exercises_by_key(session: AsyncSession, keys: set[str], lock: bool) -> dict[str, Exercise]:
    """The live exercises with these keys; `lock`: locked in id order (so two callers never lock in turn)."""
    if not keys:
        return {}
    query = admin_exercises().where(Exercise.key.in_(keys)).order_by(Exercise.id)
    if lock:
        query = query.with_for_update(of=Exercise)
    return {row.key: row for row in await session.scalars(query)}


async def taken(session: AsyncSession, column: Any, value: str, except_id: uuid.UUID | None) -> bool:
    """Whether another row (archived ones too: keys and slugs are never reused) has this value; names
    compare without case."""
    query = select(column.table.c.id).where(func.lower(column) == value.lower()).limit(1)
    if except_id:
        query = query.where(column.table.c.id != except_id)
    return await session.scalar(query) is not None


async def equipment_ids(session: AsyncSession) -> dict[str, uuid.UUID]:
    rows = await session.execute(select(Equipment.key, Equipment.id))
    return {key: row_id for key, row_id in rows}


async def set_exercise_equipment(session: AsyncSession, exercise_id: uuid.UUID, ids: list[uuid.UUID]) -> None:
    await session.execute(delete(exercise_equipment).where(exercise_equipment.c.exercise_id == exercise_id))
    if ids:
        rows = [{"exercise_id": exercise_id, "equipment_id": i, "position": n} for n, i in enumerate(ids)]
        await session.execute(insert(exercise_equipment).values(rows))


async def programs_using(
    session: AsyncSession, exercise_id: uuid.UUID
) -> Sequence[Row[str | None, str, str, str]]:
    """(program key, name, status, routine name) for every catalogue program routine using the exercise."""
    query = (
        select(WorkoutPlan.key, WorkoutPlan.name, WorkoutPlan.status, WorkoutPlanRoutine.name)
        .join(WorkoutPlanRoutine, WorkoutPlanRoutine.plan_id == WorkoutPlan.id)
        .join(WorkoutPlanExercise, WorkoutPlanExercise.routine_id == WorkoutPlanRoutine.id)
        .where(
            WorkoutPlanExercise.exercise_id == exercise_id,
            WorkoutPlan.kind == "program",
            WorkoutPlan.archived_at.is_(None),
            WorkoutPlanRoutine.archived_at.is_(None),
        )
        .distinct()
        .order_by(WorkoutPlan.key, WorkoutPlanRoutine.name)
    )
    return (await session.execute(query)).all()


async def custom_routines_using(session: AsyncSession, exercise_id: uuid.UUID) -> int:
    """How many people's routines use it (a count: their names are personal)."""
    query = (
        select(func.count(func.distinct(WorkoutPlan.id)))
        .select_from(WorkoutPlanExercise)
        .join(WorkoutPlanRoutine, WorkoutPlanRoutine.id == WorkoutPlanExercise.routine_id)
        .join(WorkoutPlan, WorkoutPlan.id == WorkoutPlanRoutine.plan_id)
        .where(WorkoutPlanExercise.exercise_id == exercise_id, WorkoutPlan.kind == "custom_routine")
    )
    return (await session.execute(query)).scalar_one()


# --- mapping ---


async def muscle_ids(session: AsyncSession, keys: list[str]) -> dict[str, uuid.UUID]:
    rows = await session.execute(
        select(AnatomicalMuscle.key, AnatomicalMuscle.id).where(AnatomicalMuscle.key.in_(keys))
    )
    return {key: row_id for key, row_id in rows}


async def next_position(session: AsyncSession, model: type[Exercise] | type[ExerciseMuscle]) -> int:
    """After every row: admin-made rows go last (DECISIONS D-22). Callers hold the `admin:exercises` lock."""
    last = await session.scalar(select(func.max(model.position)))
    return 0 if last is None else last + 1


async def set_mapping(session: AsyncSession, exercise_id: uuid.UUID, roles: dict[uuid.UUID, str]) -> None:
    """`roles` in the order the admin sent them, which the snapshot keeps. The rows reuse the exercise's
    positions, so a seed exercise keeps its place in the list and saving again never grows the numbers; only
    rows beyond the old count get new positions after every row."""
    query = select(ExerciseMuscle.position).where(ExerciseMuscle.exercise_id == exercise_id)
    positions = sorted(await session.scalars(query))
    extra = len(roles) - len(positions)
    if extra > 0:
        start = await next_position(session, ExerciseMuscle)
        positions += range(start, start + extra)
    await session.execute(delete(ExerciseMuscle).where(ExerciseMuscle.exercise_id == exercise_id))
    rows = [
        {"exercise_id": exercise_id, "muscle_id": m, "role": role, "position": position}
        for position, (m, role) in zip(positions, roles.items(), strict=False)
    ]
    await session.execute(insert(ExerciseMuscle).values(rows))


async def exercises_mapping(session: AsyncSession, muscle_id: uuid.UUID) -> Sequence[str]:
    query = (
        select(Exercise.key)
        .join(ExerciseMuscle, ExerciseMuscle.exercise_id == Exercise.id)
        .where(ExerciseMuscle.muscle_id == muscle_id, Exercise.archived_at.is_(None))
        .order_by(Exercise.key)
    )
    return (await session.scalars(query)).all()


# --- muscles and groups ---


def muscle_matches(q: str) -> ColumnElement[bool]:
    return or_(
        AnatomicalMuscle.display_name.icontains(q, autoescape=True),
        AnatomicalMuscle.common_name.icontains(q, autoescape=True),
    )


async def muscles(session: AsyncSession, params: MuscleList) -> AdminPage[AnatomicalMuscle]:
    query = muscles_query()
    if params.q:
        query = query.where(muscle_matches(params.q))
    if params.group:
        query = query.where(
            AnatomicalMuscle.group_id.in_(select(MuscleGroup.id).where(MuscleGroup.key == params.group))
        )
    return await offset_page(session, query, [AnatomicalMuscle.key], params)


async def muscle(session: AsyncSession, key: str, lock: bool = False) -> AnatomicalMuscle | None:
    query = muscles_query().where(AnatomicalMuscle.key == key).execution_options(populate_existing=True)
    if lock:
        query = query.with_for_update(of=AnatomicalMuscle)
    return await session.scalar(query)


async def muscle_keys(session: AsyncSession) -> Sequence[str]:
    return (await session.scalars(select(AnatomicalMuscle.key).order_by(AnatomicalMuscle.key))).all()


async def set_related(session: AsyncSession, muscle_id: uuid.UUID, related: list[uuid.UUID]) -> None:
    await session.execute(delete(muscle_related).where(muscle_related.c.muscle_id == muscle_id))
    if related:
        rows = [
            {"muscle_id": muscle_id, "related_muscle_id": r, "position": n} for n, r in enumerate(related)
        ]
        await session.execute(insert(muscle_related).values(rows))


async def group(session: AsyncSession, key: str, lock: bool = False) -> MuscleGroup | None:
    query = select(MuscleGroup).where(MuscleGroup.key == key, MuscleGroup.archived_at.is_(None))
    if lock:
        query = query.with_for_update()
    return await session.scalar(query)


async def group_has_muscles(session: AsyncSession, group_id: uuid.UUID) -> bool:
    query = select(AnatomicalMuscle.id).where(AnatomicalMuscle.group_id == group_id).limit(1)
    return await session.scalar(query) is not None


async def group_muscle_counts(session: AsyncSession) -> dict[uuid.UUID, int]:
    """Per group id: its muscles, in one grouped query (groups with none are absent)."""
    query = select(AnatomicalMuscle.group_id, func.count()).group_by(AnatomicalMuscle.group_id)
    return {group_id: count for group_id, count in await session.execute(query)}


async def mapped_exercise_counts(session: AsyncSession) -> dict[str, int]:
    """Per muscle key: the exercises (not archived) that map it, in one grouped query."""
    query = (
        select(AnatomicalMuscle.key, func.count(Exercise.id))
        .join(ExerciseMuscle, ExerciseMuscle.muscle_id == AnatomicalMuscle.id)
        .join(Exercise, Exercise.id == ExerciseMuscle.exercise_id)
        .where(Exercise.archived_at.is_(None))
        .group_by(AnatomicalMuscle.key)
    )
    return {key: count for key, count in await session.execute(query)}


# --- programs ---


def admin_programs() -> Select[WorkoutPlan]:
    return (
        select(WorkoutPlan)
        .where(WorkoutPlan.kind == "program", WorkoutPlan.archived_at.is_(None))
        .options(
            joinedload(WorkoutPlan.category),
            selectinload(WorkoutPlan.routines).selectinload(WorkoutPlanRoutine.exercises),
            selectinload(WorkoutPlan.schedule),
        )
        .execution_options(populate_existing=True)
    )


# The admin's order of levels (easiest first), for sorting programs by level.
LEVEL_RANK = {level: rank for rank, level in enumerate(get_args(Difficulty))}


def program_sorts() -> dict[str, Any]:
    live_routines = (
        select(func.count())
        .where(WorkoutPlanRoutine.plan_id == WorkoutPlan.id, WorkoutPlanRoutine.archived_at.is_(None))
        .scalar_subquery()
    )
    return {
        "name": WorkoutPlan.name,
        "days": WorkoutPlan.days_per_week,
        # The admin's order of levels; a draft without one goes last.
        "level": case(LEVEL_RANK, value=WorkoutPlan.level, else_=len(LEVEL_RANK)),
        "access": WorkoutPlan.access,
        "routines": live_routines,
        "status": WorkoutPlan.status,
    }


def program_matches(q: str) -> ColumnElement[bool]:
    return WorkoutPlan.name.icontains(q, autoescape=True)


async def programs(session: AsyncSession, params: ProgramList) -> AdminPage[WorkoutPlan]:
    query = admin_programs()
    if params.q:
        query = query.where(program_matches(params.q))
    if params.level:
        query = query.where(WorkoutPlan.level == params.level)
    if params.access:
        query = query.where(WorkoutPlan.access == params.access)
    if params.status:
        query = query.where(WorkoutPlan.status == params.status)
    order = ordered(program_sorts()[params.sort], WorkoutPlan.id, params.order == "desc")
    return await offset_page(session, query, order, params)


async def program(session: AsyncSession, key: str, lock: bool = False) -> WorkoutPlan | None:
    query = admin_programs().where(WorkoutPlan.key == key)
    if lock:
        query = query.with_for_update(of=WorkoutPlan)
    return await session.scalar(query)


async def category_id(session: AsyncSession, key: str) -> uuid.UUID | None:
    return await session.scalar(select(WorkoutCategory.id).where(WorkoutCategory.key == key))


async def exercise_ids(session: AsyncSession, keys: set[str]) -> dict[str, tuple[uuid.UUID, str]]:
    """key → (id, status) of the exercises (not archived) with these keys."""
    query = select(Exercise.key, Exercise.id, Exercise.status).where(
        Exercise.key.in_(keys), Exercise.archived_at.is_(None)
    )
    return {key: (row_id, status) for key, row_id, status in await session.execute(query)}


async def routine_keys_taken(session: AsyncSession, keys: list[str], plan_id: uuid.UUID | None) -> set[str]:
    """Which of these routine keys can't be used in this program: another program has them, or a removed
    (archived) routine had them."""
    query = select(WorkoutPlanRoutine.key).where(WorkoutPlanRoutine.key.in_(keys))
    if plan_id:
        query = query.where(
            or_(WorkoutPlanRoutine.plan_id != plan_id, WorkoutPlanRoutine.archived_at.is_not(None))
        )
    return {key for key in await session.scalars(query) if key}


async def routine_keys_starting(session: AsyncSession, prefix: str) -> set[str]:
    """Every routine key (archived ones too) that starts with `prefix`."""
    query = select(WorkoutPlanRoutine.key).where(WorkoutPlanRoutine.key.startswith(prefix, autoescape=True))
    return {key for key in await session.scalars(query) if key}


async def clear_schedule(session: AsyncSession, plan_id: uuid.UUID) -> None:
    """The new days are added after (same keys, so the session must forget the old ones)."""
    await session.execute(delete(WorkoutPlanSchedule).where(WorkoutPlanSchedule.plan_id == plan_id))


# Routine rows are archived and their exercises deleted in bulk without touching the loaded objects
# (synchronize_session=False): a kept routine's loaded `exercises` holding "deleted" objects would make saving
# the routine fail, and the service re-reads the program afterwards anyway.
NO_SYNC = {"synchronize_session": False}


async def archive_routines_except(session: AsyncSession, plan_id: uuid.UUID, keep: list[str]) -> None:
    """The plan's live routines not in `keep` are archived: they leave the program, their ids stay taken."""
    statement = (
        update(WorkoutPlanRoutine)
        .where(
            WorkoutPlanRoutine.plan_id == plan_id,
            WorkoutPlanRoutine.archived_at.is_(None),
            WorkoutPlanRoutine.key.not_in(keep),
        )
        .values(archived_at=func.now(), position=None)
    )
    await session.execute(statement, execution_options=NO_SYNC)


async def clear_routine_exercises(session: AsyncSession, routine_ids: list[uuid.UUID]) -> None:
    statement = delete(WorkoutPlanExercise).where(WorkoutPlanExercise.routine_id.in_(routine_ids))
    await session.execute(statement, execution_options=NO_SYNC)


# --- foods ---


FOOD_SORTS: dict[str, Any] = {
    "name": NutritionFood.display_name,
    "category": NutritionFood.category,
    "kcal": NutritionFood.kcal_100g,
    "protein": NutritionFood.protein_g_100g,
    "carbs": NutritionFood.carbs_g_100g,
    "fat": NutritionFood.fat_g_100g,
}


def food_matches(q: str) -> ColumnElement[bool]:
    return NutritionFood.display_name.icontains(q, autoescape=True)


async def foods(session: AsyncSession, params: FoodList) -> AdminPage[NutritionFood]:
    query = foods_query()
    if params.q:
        query = query.where(food_matches(params.q))
    if params.category:
        query = query.where(NutritionFood.category == params.category)
    if params.diet:
        query = query.where(NutritionFood.diet_tags.contains([params.diet]))
    order = ordered(FOOD_SORTS[params.sort], NutritionFood.id, params.order == "desc")
    return await offset_page(session, query, order, params)


async def food(session: AsyncSession, key: str, lock: bool = False) -> NutritionFood | None:
    query = foods_query().where(NutritionFood.key == key).execution_options(populate_existing=True)
    if lock:
        query = query.with_for_update(of=NutritionFood)
    return await session.scalar(query)


async def portions_in_use(session: AsyncSession, food_id: uuid.UUID) -> set[str]:
    """Portion keys someone logged or a meal plan uses (they can't be removed)."""
    logged = select(FoodPortion.key).join(UserMeal, UserMeal.portion_id == FoodPortion.id)
    planned = select(FoodPortion.key).join(MealPlanItem, MealPlanItem.portion_id == FoodPortion.id)
    query = logged.where(FoodPortion.food_id == food_id).union(planned.where(FoodPortion.food_id == food_id))
    return set(await session.scalars(query))


# --- featured ---


async def featured(session: AsyncSession, params: FeaturedList) -> AdminPage[FeaturedItem]:
    query = select(FeaturedItem)
    if params.slot:
        query = query.where(FeaturedItem.slot == params.slot)
    if params.item_id:
        query = query.where(FeaturedItem.item_key == params.item_id)
    order = [FeaturedItem.slot, FeaturedItem.start_on.desc(), FeaturedItem.id]
    return await offset_page(session, query, order, params)


async def featured_item(session: AsyncSession, item_id: uuid.UUID) -> FeaturedItem | None:
    return await session.get(FeaturedItem, item_id, with_for_update=True)


async def featured_clash(
    session: AsyncSession, slot: str, start: date, end: date, except_id: uuid.UUID | None
) -> FeaturedItem | None:
    """Another entry of the slot whose dates overlap (dates inclusive)."""
    query = select(FeaturedItem).where(
        FeaturedItem.slot == slot, FeaturedItem.start_on <= end, FeaturedItem.end_on >= start
    )
    if except_id:
        query = query.where(FeaturedItem.id != except_id)
    return await session.scalar(query.limit(1))


async def published_item(session: AsyncSession, slot: str, key: str) -> bool:
    """The slot's item exists and is published (foods have no drafts)."""
    if slot == "nutrition_food":
        query = select(NutritionFood.id).where(NutritionFood.key == key, NutritionFood.archived_at.is_(None))
    elif slot == "explore_exercise":
        query = select(Exercise.id).where(
            Exercise.key == key, Exercise.status == "published", Exercise.archived_at.is_(None)
        )
    else:
        query = select(WorkoutPlan.id).where(
            WorkoutPlan.key == key,
            WorkoutPlan.kind == "program",
            WorkoutPlan.status == "published",
            WorkoutPlan.archived_at.is_(None),
        )
    return await session.scalar(query) is not None


# --- list summaries (one pass over each table) ---


async def exercises_summary(session: AsyncSession) -> Row[int, int, int, int]:
    """(total, published, draft, media_pending) of the live exercises; media pending = no slot has a file."""
    has_file = exists().where(ExerciseMedia.exercise_id == Exercise.id, ExerciseMedia.status == "ready")
    query = select(
        func.count(),
        func.count().filter(Exercise.status == "published"),
        func.count().filter(Exercise.status == "draft"),
        func.count().filter(~has_file),
    ).where(Exercise.archived_at.is_(None))
    return (await session.execute(query)).one()


async def programs_summary(session: AsyncSession) -> Row[int, int, int, int]:
    """(total, published, draft, premium) of the live catalogue programs."""
    query = select(
        func.count(),
        func.count().filter(WorkoutPlan.status == "published"),
        func.count().filter(WorkoutPlan.status == "draft"),
        func.count().filter(WorkoutPlan.access == "premium"),
    ).where(WorkoutPlan.kind == "program", WorkoutPlan.archived_at.is_(None))
    return (await session.execute(query)).one()


async def foods_summary(session: AsyncSession, diets: Sequence[str]) -> tuple[int, ...]:
    """(total, then one count per diet tag in `diets`) of the live foods."""
    per_diet = (func.count().filter(NutritionFood.diet_tags.contains([diet])) for diet in diets)
    query = select(func.count(), *per_diet).where(NutritionFood.archived_at.is_(None))
    return tuple((await session.execute(query)).one())


# --- the top bar's search: each list's own `q`, a few rows, names only ---


async def search_exercises(session: AsyncSession, q: str, limit: int) -> Sequence[Row[str, str, str]]:
    query = (
        select(Exercise.key, Exercise.name, Exercise.category)
        .where(Exercise.archived_at.is_(None), exercise_matches(q))
        .order_by(Exercise.name, Exercise.id)
        .limit(limit)
    )
    return (await session.execute(query)).all()


async def search_programs(
    session: AsyncSession, q: str, limit: int
) -> Sequence[Row[str | None, str, str | None]]:
    query = (
        select(WorkoutPlan.key, WorkoutPlan.name, WorkoutCategory.name)
        .outerjoin(WorkoutCategory, WorkoutCategory.id == WorkoutPlan.category_id)
        .where(WorkoutPlan.kind == "program", WorkoutPlan.archived_at.is_(None), program_matches(q))
        .order_by(WorkoutPlan.name, WorkoutPlan.id)
        .limit(limit)
    )
    return (await session.execute(query)).all()


async def search_foods(session: AsyncSession, q: str, limit: int) -> Sequence[Row[str, str, str]]:
    query = (
        select(NutritionFood.key, NutritionFood.display_name, NutritionFood.category)
        .where(NutritionFood.archived_at.is_(None), food_matches(q))
        .order_by(NutritionFood.display_name, NutritionFood.id)
        .limit(limit)
    )
    return (await session.execute(query)).all()


async def search_muscles(session: AsyncSession, q: str, limit: int) -> Sequence[Row[str, str, str]]:
    query = (
        select(AnatomicalMuscle.key, AnatomicalMuscle.display_name, AnatomicalMuscle.common_name)
        .where(muscle_matches(q))
        .order_by(AnatomicalMuscle.display_name, AnatomicalMuscle.id)
        .limit(limit)
    )
    return (await session.execute(query)).all()
