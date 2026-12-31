"""The public catalogue: muscles, exercises, programs and foods.

Responses are cached in Redis as gzipped JSON per (path, validated parameters, catalogue version),
and the same make the ETag, so a new seed or admin publish (which bumps the version) changes both at once
(ARCHITECTURE §19).
"""

import gzip
import hashlib
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

import structlog
from pydantic import BaseModel
from pydantic_core import to_json
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.storage import Storage
from app.core.errors import AppError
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
from app.services.video import STORED_TYPE as VIDEO_TYPE

log = structlog.get_logger()

# Versions change the key, so old entries are never read again; the TTL only frees the memory.
CACHE_TTL_S = 3600
# Raise it when an answer gains or loses a field: the same catalogue version then gets new ETags and cache
# entries, so no phone or cache keeps the old shape.
BODY_FORMAT = 4
# Security bound: how long the presigned link behind an exercise video stays valid. The redirect to it is
# cached for less, so a cached redirect never points at an expired link.
VIDEO_LINK_TTL_S = 900
VIDEO_REDIRECT_MAX_AGE_S = 300
Body = BaseModel | list[Any]
# An exercise's texts (the rest are ids, enums and numbers).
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
    def __init__(self, session: AsyncSession, redis: Redis, meta: MetaService, storage: Storage) -> None:
        self.session = session
        self.redis = redis
        self.storage = storage
        self.meta_service = meta  # the plan check (`meta` is the catalogue's own method)
        self.version: tuple[int, datetime | None] | None = None

    async def catalog_version(self) -> tuple[int, datetime | None]:
        """Read once per request, so the ETag and the body it names agree."""
        if self.version is None:
            self.version = await repo.catalog_version(self.session)
        return self.version

    # --- caching ---

    async def etag(self, path: str, params: tuple[object, ...]) -> str:
        """`params` are validated models and values, serialised in their fixed field order."""
        version, _ = await self.catalog_version()
        digest = hashlib.sha256(to_json([BODY_FORMAT, version, path, params])).hexdigest()[:32]
        return f'"{digest}"'

    async def cached_gzip(self, etag: str, build: Callable[[], Awaitable[Body]], *, store: bool) -> bytes:
        """The body as gzipped JSON, compressed once when it's built rather than on every request (the
        snapshot takes 4-23 ms to compress; a cache hit is ~2.5 ms)."""
        if not store:
            return gzip_json(await build())
        key = f"catalog:gz:{etag}"
        # The cache only saves work: when its Redis is down the database answers (auth's Redis checks, by
        # contrast, fail closed). Only the error type is logged, never a key or a body.
        try:
            cached: bytes | None = await self.redis.get(key)
        except RedisError as exc:
            log.warning("catalogue_cache_unavailable", error_type=type(exc).__name__)
            return gzip_json(await build())
        if cached is not None:
            return cached
        body = gzip_json(await build())
        try:
            await self.redis.set(key, body, ex=CACHE_TTL_S)
        except RedisError as exc:
            log.warning("catalogue_cache_unavailable", error_type=type(exc).__name__)
        return body

    async def meta(self) -> out.CatalogMeta:
        version, updated_at = await self.catalog_version()
        return out.CatalogMeta(catalog_version=version, updated_at=updated_at)

    # --- muscles ---

    async def muscle_groups(self) -> list[out.MuscleGroup]:
        return [
            out.MuscleGroup(
                id=group.key,
                order=group.sort_order,
                icon=group.icon,
                **values_of(group, "display_name", "group_word", "icon_label"),
            )
            for group in await repo.muscle_groups(self.session)
        ]

    async def muscles(
        self,
        filters: out.MuscleFilters,
        request: CatalogueParams,
    ) -> CataloguePage[out.Muscle]:
        rows = await repo.muscles(self.session, filters, request)
        return CataloguePage(
            items=[muscle_body(row) for row in rows.items],
            next_cursor=rows.next_cursor,
            total=rows.total,
        )

    async def muscle(self, key: str) -> out.Muscle:
        return muscle_body(await self.find(repo.muscle(self.session, key)))

    async def muscle_exercises(
        self,
        key: str,
        role: str | None,
        request: CatalogueParams,
    ) -> CataloguePage[out.MuscleExercise]:
        muscle = await self.find(repo.muscle(self.session, key))
        rows = await repo.muscle_exercises(self.session, muscle.id, role, request)
        return CataloguePage(
            items=[out.MuscleExercise(**card(row), role=row_role) for row, row_role in rows.items],
            next_cursor=rows.next_cursor,
            total=rows.total,
        )

    # --- exercises, equipment ---

    async def exercises(
        self,
        filters: out.ExerciseFilters,
        request: CatalogueParams,
    ) -> CataloguePage[out.ExerciseCard]:
        rows = await repo.exercises(self.session, filters, request)
        return CataloguePage(
            items=[out.ExerciseCard(**card(row)) for row in rows.items],
            next_cursor=rows.next_cursor,
            total=rows.total,
        )

    async def exercise(self, key: str) -> out.Exercise:
        row = await self.find(repo.exercise(self.session, key))
        slots = {slot.kind: out.MediaSlot(status=slot.status, url=None) for slot in row.media}
        pending = out.MediaSlot(status="pending", url=None)
        return out.Exercise(
            **card(row),
            **values_of(row, *EXERCISE_TEXTS),
            slug=row.slug,
            recommended_sets=row.recommended_sets,
            equipment_match=row.equipment_match,
            muscles=[out.ExerciseMuscleRole(id=m.muscle.key, role=m.role) for m in row.muscles],
            media=out.ExerciseMedia(image=slots.get("image", pending), video=slots.get("video", pending)),
            similar=list(await repo.similar_exercises(self.session, row)),
        )

    async def video_link(self, key: str) -> str:
        """A short-lived link to a published exercise's current video (404 when it has none)."""
        object_key = await repo.current_video_key(self.session, key)
        if object_key is None:
            raise AppError(ErrorCode.NOT_FOUND)
        return await self.storage.presign_get(object_key, VIDEO_TYPE, VIDEO_LINK_TTL_S)

    async def equipment(self) -> list[out.Equipment]:
        return [
            out.Equipment(id=row.key, **values_of(row, "display_name"))
            for row in await repo.equipment(self.session)
        ]

    async def workout_categories(self) -> list[out.WorkoutCategory]:
        return [
            out.WorkoutCategory(
                id=row.key,
                level=row.level,
                days_per_week=row.days_per_week,
                **values_of(row, "name", "description", "equipment_note"),
            )
            for row in await repo.workout_categories(self.session)
        ]

    # --- the snapshot ---

    async def snapshot(self) -> out.CatalogSnapshot:
        """Everything published, in the shape and order of the phone's seed files, in a fixed number of
        queries."""
        version, _ = await self.catalog_version()
        exercises = await repo.all_published_exercises(self.session)
        links = sorted(
            ((row.key, link) for row in exercises for link in row.muscles),
            key=lambda pair: (pair[1].position, pair[0]),
        )
        return out.CatalogSnapshot(
            catalog_version=version,
            muscles=[muscle_body(row) for row in await repo.all_muscles(self.session)],
            muscle_groups=await self.muscle_groups(),
            exercises=[catalog_exercise(row) for row in exercises],
            exercise_muscles=[
                out.CatalogMapping(exercise_id=key, muscle_id=link.muscle.key, role=link.role)
                for key, link in links
            ],
            equipment=await self.equipment(),
            workout_categories=await self.workout_categories(),
        )

    # --- programs ---

    async def programs(
        self,
        filters: out.ProgramFilters,
        request: CatalogueParams,
    ) -> CataloguePage[out.ProgramCard]:
        rows = await repo.programs(self.session, filters, request)
        return CataloguePage(
            items=[out.ProgramCard(**program_card(row)) for row in rows.items],
            next_cursor=rows.next_cursor,
            total=rows.total,
        )

    async def check_program_access(self, key: str, caller: Caller | None) -> bool:
        """Premium programs are listed for everyone, but while plan limits are on only Premium members read
        the body (spec §26, DECISIONS D-19, D-24). Returns True for a premium program, whose body must not sit
        in shared caches: also with the limits off, or a cache could still serve it after they go on."""
        access = await repo.program_access(self.session, key)
        if access is None:
            raise AppError(ErrorCode.NOT_FOUND)
        if access == "free":
            return False
        if (await self.meta_service.plans()).limits_enabled:
            if caller is None:
                raise AppError(ErrorCode.UNAUTHENTICATED)
            await require_premium(self.meta_service, caller.user.id)
        return True

    async def program(self, key: str) -> out.Program:
        row = await self.find(repo.program(self.session, key))
        days = sorted(row.schedule, key=lambda day: WEEKDAYS.index(day.weekday))
        return out.Program(
            **program_card(row),
            schedule=[
                out.ScheduleDay(day=day.weekday, routine_id=day.routine.key if day.routine else None)
                for day in days
            ],
            routines=[
                out.Routine(
                    id=routine.key or "",
                    name=routine.name,
                    estimated_minutes=routine.estimated_minutes,
                    **values_of(routine, "focus"),
                    exercises=[
                        out.RoutineExercise(
                            exercise_id=item.exercise_ref,
                            sets=item.sets,
                            reps=item.reps,
                            rest_s=item.rest_s,
                            **values_of(item, "notes"),
                        )
                        for item in routine.exercises
                    ],
                )
                for routine in row.routines
            ],
        )

    # --- nutrition ---

    async def foods(
        self,
        filters: out.FoodFilters,
        request: CatalogueParams,
    ) -> CataloguePage[out.Food]:
        rows = await repo.foods(self.session, filters, request)
        return CataloguePage(
            items=[food_body(row) for row in rows.items], next_cursor=rows.next_cursor, total=rows.total
        )

    async def food(self, key: str) -> out.Food:
        return food_body(await self.find(repo.food(self.session, key)))

    async def meal_plans(self) -> list[out.MealPlan]:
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
                    **values_of(plan, "name"),
                )
            )
        return plans

    async def find[T](self, lookup: Awaitable[T | None]) -> T:
        row = await lookup
        if row is None:
            raise AppError(ErrorCode.NOT_FOUND)
        return row


def values_of(row: Any, *fields: str) -> dict[str, Any]:
    """`{field: row.field}`, for the text fields a response copies from its row."""
    return {field: getattr(row, field) for field in fields}


def gzip_json(body: Body) -> bytes:
    # mtime=0: the same body always gives the same bytes.
    return gzip.compress(to_json(body), mtime=0)


def muscle_body(row: AnatomicalMuscle) -> out.Muscle:
    return out.Muscle(
        id=row.key,
        group=row.group.key,
        related=[muscle.key for muscle in row.related],
        layer=row.layer,
        views=row.views,
        **values_of(row, "display_name", "common_name", "location", "primary_function", "secondary_function"),
    )


def media_status(row: Exercise) -> str:
    """An exercise's media: `ready` once a slot has a file, `failed` when an upload was refused and none has,
    else `pending`."""
    statuses = {slot.status for slot in row.media}
    return "ready" if "ready" in statuses else "failed" if "failed" in statuses else "pending"


def card(row: Exercise) -> dict[str, Any]:
    """The ExerciseCard fields, shared by lists, a muscle's exercises and the detail."""
    return {
        "id": row.key,
        "category": row.category,
        "difficulty": row.difficulty,
        "exercise_type": row.exercise_type,
        "equipment_ids": [item.key for item in row.equipment],
        "primary_muscles": [m.muscle.key for m in row.muscles if m.role == "primary"],
        "thumbnail_url": None,
        "media_status": media_status(row),
        **values_of(row, "name"),
    }


def catalog_exercise(row: Exercise) -> out.CatalogExercise:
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
        media=video_path(row),
        media_status=media_status(row),
        **values_of(row, "name", *EXERCISE_TEXTS),
    )


def video_path(row: Exercise) -> str | None:
    """The stable link to the exercise's current video, or None. `v` is the file's version, so a new upload
    is a new URL that no phone or cache has stored."""
    for slot in row.media:
        if slot.kind == "video" and slot.status == "ready" and slot.current_file is not None:
            return f"/api/v1/exercises/{row.key}/video?v={slot.current_file.version}"
    return None


def program_card(row: WorkoutPlan) -> dict[str, Any]:
    return {
        "id": row.key,
        "name": row.name,
        "category_id": row.category.key if row.category else None,
        "level": row.level,
        "weeks": row.weeks,
        "days_per_week": row.days_per_week,
        "access": row.access,
        **values_of(row, "description"),
    }


def food_body(row: NutritionFood) -> out.Food:
    return out.Food(
        id=row.key,
        display_name=row.display_name,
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
                **values_of(p, "label"),
            )
            for p in row.portions
        ],
        estimate=row.estimate,
        source=row.source,
        note=row.note,
        flag=row.flag,
    )
