"""The public catalogue: muscles, exercises, programs and foods, in English or Hindi.

Responses are cached in Redis as JSON per (path, validated parameters, language, catalogue version), and the
same make the ETag, so a new seed or admin publish (which bumps the version) changes both at once
(ARCHITECTURE §19).
"""

import hashlib
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import BaseModel
from pydantic_core import to_json
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.i18n import Language, localized
from app.core.messages import ErrorCode
from app.core.pagination import CataloguePage, CatalogueParams
from app.models.catalogue import AnatomicalMuscle, Exercise
from app.models.nutrition import MEALS, NutritionFood
from app.models.programs import WEEKDAYS, WorkoutPlan
from app.repositories import catalogue as repo
from app.schemas import catalogue as out
from app.services.auth import Caller
from app.services.meta import MetaService
from app.services.users import require_premium

# Versions change the key, so old entries are never read again; the TTL only frees the memory.
CACHE_TTL_S = 3600
Body = BaseModel | list[Any]
# An exercise's translated texts (the rest are ids, enums and numbers).
EXERCISE_TEXTS = (
    "description",
    "starting_position",
    "movement_steps",
    "breathing",
    "common_mistakes",
    "safety",
    "recommended_reps",
    "recommended_rest",
    "unlisted_equipment",
)


class CatalogueService:
    def __init__(self, session: AsyncSession, redis: Redis, meta: MetaService) -> None:
        self.session = session
        self.redis = redis
        self.meta_service = meta  # the plan check (`meta` is the catalogue's own method)

    # --- caching ---

    async def etag(self, lang: Language, path: str, params: tuple[object, ...]) -> str:
        """`params` are validated models and values, serialised in their fixed field order."""
        version, _ = await repo.catalog_version(self.session)
        digest = hashlib.sha256(to_json([version, lang, path, params])).hexdigest()[:32]
        return f'"{digest}"'

    async def cached_json(self, etag: str, build: Callable[[], Awaitable[Body]], *, store: bool) -> bytes:
        if not store:
            return to_json(await build())
        key = f"catalog:{etag}"
        body: bytes | None = await self.redis.get(key)
        if body is None:
            body = to_json(await build())
            await self.redis.set(key, body, ex=CACHE_TTL_S)
        return body

    async def meta(self) -> out.CatalogMeta:
        version, updated_at = await repo.catalog_version(self.session)
        return out.CatalogMeta(catalog_version=version, i18n_reviewed=False, updated_at=updated_at)

    # --- muscles ---

    async def muscle_groups(self, lang: Language) -> list[out.MuscleGroup]:
        return [
            out.MuscleGroup(
                id=group.key, order=group.sort_order, **localized(group, lang, "display_name", "group_word")
            )
            for group in await repo.muscle_groups(self.session)
        ]

    async def muscles(
        self, filters: out.MuscleFilters, request: CatalogueParams, lang: Language
    ) -> CataloguePage[out.Muscle]:
        rows = await repo.muscles(self.session, filters, request)
        return CataloguePage(
            items=[muscle_body(row, lang) for row in rows.items],
            next_cursor=rows.next_cursor,
            total=rows.total,
        )

    async def muscle(self, key: str, lang: Language) -> out.Muscle:
        return muscle_body(await self.find(repo.muscle(self.session, key)), lang)

    async def muscle_exercises(
        self, key: str, role: str | None, request: CatalogueParams, lang: Language
    ) -> CataloguePage[out.MuscleExercise]:
        muscle = await self.find(repo.muscle(self.session, key))
        rows = await repo.muscle_exercises(self.session, muscle.id, role, request)
        return CataloguePage(
            items=[out.MuscleExercise(**card(row, lang), role=row_role) for row, row_role in rows.items],
            next_cursor=rows.next_cursor,
            total=rows.total,
        )

    # --- exercises, equipment ---

    async def exercises(
        self, filters: out.ExerciseFilters, request: CatalogueParams, lang: Language
    ) -> CataloguePage[out.ExerciseCard]:
        rows = await repo.exercises(self.session, filters, request)
        return CataloguePage(
            items=[out.ExerciseCard(**card(row, lang)) for row in rows.items],
            next_cursor=rows.next_cursor,
            total=rows.total,
        )

    async def exercise(self, key: str, lang: Language) -> out.Exercise:
        row = await self.find(repo.exercise(self.session, key))
        slots = {slot.kind: out.MediaSlot(status=slot.status, url=None) for slot in row.media}
        pending = out.MediaSlot(status="pending", url=None)
        return out.Exercise(
            **card(row, lang),
            **localized(row, lang, *EXERCISE_TEXTS),
            slug=row.slug,
            recommended_sets=row.recommended_sets,
            equipment_match=row.equipment_match,
            muscles=[
                out.ExerciseMuscleRole(id=m.muscle.key, role=m.role)
                for m in sorted(row.muscles, key=lambda m: (m.role, m.muscle.key))
            ],
            media=out.ExerciseMedia(image=slots.get("image", pending), video=slots.get("video", pending)),
            similar=list(await repo.similar_exercises(self.session, row.id)),
        )

    async def equipment(self, lang: Language) -> list[out.Equipment]:
        return [
            out.Equipment(id=row.key, **localized(row, lang, "display_name"))
            for row in await repo.equipment(self.session)
        ]

    async def workout_categories(self, lang: Language) -> list[out.WorkoutCategory]:
        return [
            out.WorkoutCategory(
                id=row.key,
                level=row.level,
                days_per_week=row.days_per_week,
                **localized(row, lang, "name", "description", "equipment_note"),
            )
            for row in await repo.workout_categories(self.session)
        ]

    # --- the snapshot ---

    async def snapshot(self, lang: Language) -> out.CatalogSnapshot:
        """Everything published, in the shape of the phone's seed files: a fixed number of queries."""
        version, _ = await repo.catalog_version(self.session)
        exercises = await repo.all_published_exercises(self.session)
        return out.CatalogSnapshot(
            catalog_version=version,
            lang=lang,
            muscles=[muscle_body(row, lang) for row in await repo.all_muscles(self.session)],
            muscle_groups=await self.muscle_groups(lang),
            exercises=[catalog_exercise(row, lang) for row in exercises],
            exercise_muscles=[
                out.CatalogMapping(exercise_id=row.key, muscle_id=link.muscle.key, role=link.role)
                for row in exercises
                for link in sorted(row.muscles, key=lambda link: (link.role, link.muscle.key))
            ],
            equipment=await self.equipment(lang),
            workout_categories=await self.workout_categories(lang),
        )

    # --- programs ---

    async def programs(
        self, filters: out.ProgramFilters, request: CatalogueParams, lang: Language
    ) -> CataloguePage[out.ProgramCard]:
        rows = await repo.programs(self.session, filters, request)
        return CataloguePage(
            items=[out.ProgramCard(**program_card(row, lang)) for row in rows.items],
            next_cursor=rows.next_cursor,
            total=rows.total,
        )

    async def check_program_access(self, key: str, caller: Caller | None) -> bool:
        """Premium programs are listed for everyone, but only Premium members read the body (spec §26,
        DECISIONS D-19). Returns True for a premium program, whose body must not sit in shared caches."""
        access = await repo.program_access(self.session, key)
        if access is None:
            raise AppError(ErrorCode.NOT_FOUND)
        if access == "free":
            return False
        if caller is None:
            raise AppError(ErrorCode.UNAUTHENTICATED)
        await require_premium(self.meta_service, caller.user.id)
        return True

    async def program(self, key: str, lang: Language) -> out.Program:
        row = await self.find(repo.program(self.session, key))
        days = sorted(row.schedule, key=lambda day: WEEKDAYS.index(day.weekday))
        return out.Program(
            **program_card(row, lang),
            schedule=[
                out.ScheduleDay(day=day.weekday, routine_id=day.routine.key if day.routine else None)
                for day in days
            ],
            routines=[
                out.Routine(
                    id=routine.key or "",
                    name=routine.name,
                    estimated_minutes=routine.estimated_minutes,
                    **localized(routine, lang, "focus"),
                    exercises=[
                        out.RoutineExercise(
                            exercise_id=item.exercise.key,
                            sets=item.sets,
                            reps=item.reps,
                            rest_s=item.rest_s,
                            **localized(item, lang, "notes"),
                        )
                        for item in routine.exercises
                    ],
                )
                for routine in row.routines
            ],
        )

    # --- nutrition ---

    async def foods(
        self, filters: out.FoodFilters, request: CatalogueParams, lang: Language
    ) -> CataloguePage[out.Food]:
        rows = await repo.foods(self.session, filters, request)
        return CataloguePage(
            items=[food_body(row, lang) for row in rows.items], next_cursor=rows.next_cursor, total=rows.total
        )

    async def food(self, key: str, lang: Language) -> out.Food:
        return food_body(await self.find(repo.food(self.session, key)), lang)

    async def meal_plans(self, lang: Language) -> list[out.MealPlan]:
        plans = []
        for plan in await repo.meal_plans(self.session):
            meals: dict[str, list[out.MealItem]] = {meal: [] for meal in MEALS}
            for item in plan.items:
                meals[item.meal].append(
                    out.MealItem(
                        food_id=item.food.key, portion_id=item.portion.key, quantity=float(item.quantity)
                    )
                )
            plans.append(
                out.MealPlan(
                    id=plan.key,
                    diet_type=plan.diet_type,
                    modifiers=plan.modifiers,
                    sample=plan.sample,
                    meals=meals,
                    **localized(plan, lang, "name"),
                )
            )
        return plans

    async def find[T](self, lookup: Awaitable[T | None]) -> T:
        row = await lookup
        if row is None:
            raise AppError(ErrorCode.NOT_FOUND)
        return row


def muscle_body(row: AnatomicalMuscle, lang: Language) -> out.Muscle:
    return out.Muscle(
        id=row.key,
        group=row.group.key,
        related=[muscle.key for muscle in row.related],
        layer=row.layer,
        views=row.views,
        **localized(
            row, lang, "display_name", "common_name", "location", "primary_function", "secondary_function"
        ),
    )


def media_status(row: Exercise) -> str:
    """An exercise's media: `ready` once a slot has a file, `failed` when an upload was refused and none has,
    else `pending`."""
    statuses = {slot.status for slot in row.media}
    return "ready" if "ready" in statuses else "failed" if "failed" in statuses else "pending"


def card(row: Exercise, lang: Language) -> dict[str, Any]:
    """The ExerciseCard fields, shared by lists, a muscle's exercises and the detail."""
    return {
        "id": row.key,
        "category": row.category,
        "difficulty": row.difficulty,
        "exercise_type": row.exercise_type,
        "equipment_ids": [item.key for item in row.equipment],
        "primary_muscles": sorted(m.muscle.key for m in row.muscles if m.role == "primary"),
        "thumbnail_url": None,
        "media_status": media_status(row),
        **localized(row, lang, "name"),
    }


def catalog_exercise(row: Exercise, lang: Language) -> out.CatalogExercise:
    return out.CatalogExercise(
        id=row.key,
        slug=row.slug,
        category=row.category,
        difficulty=row.difficulty,
        exercise_type=row.exercise_type,
        equipment_ids=[item.key for item in row.equipment],
        equipment_match=row.equipment_match,
        recommended_sets=row.recommended_sets,
        thumbnail=None,
        media=None,
        media_status=media_status(row),
        **localized(row, lang, "name", *EXERCISE_TEXTS),
    )


def program_card(row: WorkoutPlan, lang: Language) -> dict[str, Any]:
    return {
        "id": row.key,
        "name": row.name,
        "category_id": row.category.key if row.category else None,
        "level": row.level,
        "weeks": row.weeks,
        "days_per_week": row.days_per_week,
        "access": row.access,
        **localized(row, lang, "description"),
    }


def food_body(row: NutritionFood, lang: Language) -> out.Food:
    return out.Food(
        id=row.key,
        display_name=row.display_name,
        hindi_name=row.hindi_name,
        diet_tags=row.diet_tags,
        category=row.category,
        state=row.state,
        per_100g=out.Per100g(
            kcal=float(row.kcal_100g),
            protein_g=float(row.protein_g_100g),
            carbs_g=float(row.carbs_g_100g),
            fat_g=float(row.fat_g_100g),
        ),
        portions=[
            out.Portion(
                id=p.key,
                grams=float(p.grams),
                approx=p.approx,
                basis=p.basis,
                flag=p.flag,
                **localized(p, lang, "label"),
            )
            for p in row.portions
        ],
        estimate=row.estimate,
        source=row.source,
        note=row.note,
        flag=row.flag,
    )
