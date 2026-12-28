"""Custom routines and favourite exercises (API.md §7). A routine is created or replaced whole by its phone id
(like C1); while plan limits are on, the free plan keeps up to 3 (DECISIONS D-19, D-24)."""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, field_error
from app.core.instants import local_time, offset_minutes
from app.core.messages import ErrorCode, FieldError
from app.core.own_refs import own_uuid
from app.models.auth import User
from app.models.programs import WEEKDAYS, WorkoutPlan
from app.repositories import own_exercises, workouts
from app.repositories import routines as repo
from app.schemas.routines import CustomRoutine, CustomRoutineExercise, RoutineUpload
from app.services.meta import MetaService
from app.services.users import plan_of

# Against abuse while plan limits are off; far more than anyone makes by hand.
MAX_ROUTINES = 200


def routine_of(plan: WorkoutPlan) -> CustomRoutine:
    routine = plan.routines[0]
    return CustomRoutine(
        id=plan.client_id or "",
        name=plan.name,
        focus=routine.focus,
        estimated_minutes=routine.estimated_minutes,
        days=sorted((day.weekday for day in plan.schedule), key=WEEKDAYS.index),
        source_routine_id=plan.source_routine_ref,
        created_at=local_time(plan.created_at, plan.tz_offset_min or 0),
        updated_at=plan.updated_at,
        exercises=[
            CustomRoutineExercise(
                exercise_id=row.exercise_ref,
                sets=row.sets,
                reps=row.reps,
                rest_s=row.rest_s,
                notes=row.notes,
                kg=float(row.target_kg) if row.target_kg is not None else None,
                superset=row.superset,
            )
            for row in routine.exercises
        ],
    )


class RoutinesService:
    def __init__(self, session: AsyncSession, meta: MetaService) -> None:
        self.session = session
        self.meta = meta

    async def routines(self, user_id: uuid.UUID) -> list[CustomRoutine]:
        return [routine_of(plan) for plan in await repo.routines(self.session, user_id)]

    async def save(self, user: User, client_id: str, upload: RoutineUpload) -> tuple[CustomRoutine, bool]:
        """Create or replace. Returns (routine, created). A new routine may be refused (`check_room`);
        replacing one always works."""
        await repo.lock_routines(self.session, user.id)
        refs = {exercise.exercise_id for exercise in upload.exercises}
        found = await workouts.exercise_refs(self.session, user.id, refs)
        for i, exercise in enumerate(upload.exercises):
            if exercise.exercise_id not in found:
                raise field_error(f"exercises[{i}].exercise_id", FieldError.FIELD_INVALID)
        plan_values: dict[str, object] = {"name": upload.name, "source_routine_ref": upload.source_routine_id}
        if upload.created_at:
            plan_values["created_at"] = upload.created_at
            plan_values["tz_offset_min"] = offset_minutes(upload.created_at)
        plan_id, created = await repo.upsert_routine(self.session, user.id, client_id, plan_values)
        if created:
            await self.check_room(user.id)
        await repo.replace_content(
            self.session,
            plan_id,
            {"name": upload.name, "focus": upload.focus, "estimated_minutes": upload.estimated_minutes},
            [
                {
                    "exercise_id": found[exercise.exercise_id].exercise_id,
                    "user_exercise_id": found[exercise.exercise_id].user_exercise_id,
                    "sets": exercise.sets,
                    "reps": exercise.reps,
                    "rest_s": exercise.rest_s,
                    "notes": exercise.notes,
                    "target_kg": exercise.kg,
                    "superset": exercise.superset,
                }
                for exercise in upload.exercises
            ],
            upload.days,
        )
        (plan,) = await repo.routines(self.session, user.id, client_id)
        await self.session.commit()
        return routine_of(plan), created

    async def check_room(self, user_id: uuid.UUID) -> None:
        """Plan limits on: past the free plan's `plans.free_routines` → 403 `premium_required`. Off: past
        `MAX_ROUTINES` → 422. Counts the new routine too, under the lock, so two creates at once can't both
        pass."""
        plans = await self.meta.plans()
        count = await repo.routine_count(self.session, user_id)
        if not plans.limits_enabled:
            if count > MAX_ROUTINES:
                raise field_error("routines", FieldError.TOO_LARGE, max=MAX_ROUTINES)
        elif count > plans.free_routines and await plan_of(self.meta, user_id) != "premium":
            raise AppError(ErrorCode.PREMIUM_REQUIRED)

    async def delete(self, user_id: uuid.UUID, client_id: str) -> None:
        await repo.delete_routine(self.session, user_id, client_id)
        await self.session.commit()

    async def favorites(self, user_id: uuid.UUID) -> list[str]:
        return await repo.favorite_keys(self.session, user_id)

    async def add_favorite(self, user_id: uuid.UUID, exercise_ref: str) -> None:
        """A catalogue exercise or an own one (not a deleted one)."""
        if client_uuid := own_uuid(exercise_ref):
            known = await own_exercises.set_favorite(self.session, user_id, client_uuid, favorite=True)
        else:
            found = await workouts.catalogue_refs(self.session, user_id, {exercise_ref}, workout=False)
            exercise_id = found[exercise_ref].exercise_id if found else None
            known = exercise_id is not None
            if exercise_id is not None:
                await repo.add_favorite(self.session, user_id, exercise_id)
        if not known:
            # A sync route: never 404 (ARCHITECTURE §7.2).
            raise field_error("exercise_id", FieldError.FIELD_INVALID)
        await self.session.commit()

    async def remove_favorite(self, user_id: uuid.UUID, exercise_ref: str) -> None:
        if client_uuid := own_uuid(exercise_ref):
            await own_exercises.set_favorite(self.session, user_id, client_uuid, favorite=False)
        else:
            await repo.remove_favorite(self.session, user_id, exercise_ref)
        await self.session.commit()
