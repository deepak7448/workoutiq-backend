"""The phone's workout sync (API.md §4): create-or-replace, set reconcile, history reads, and the automatic-
count deletion. Every read and write is the caller's own (another person's workout is simply not found)."""

import uuid
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from arq.connections import ArqRedis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, field_error, field_problem
from app.core.messages import ErrorCode, FieldError
from app.core.pagination import KeysetPage, KeysetParams
from app.repositories import heart_rate, workouts
from app.repositories.workouts import SET_FIELDS, Block
from app.schemas.meta import WorkoutLimits
from app.schemas.workouts import (
    FlatSetUpload,
    HeartRateSummary,
    Set,
    SetUpload,
    SyncedSet,
    SyncedSets,
    Workout,
    WorkoutExercise,
    WorkoutSummary,
    WorkoutUpload,
)
from app.services.heart_rate import summary_of, workout_ref
from app.services.meta import MetaService
from app.services.progress import REVISION_TTL_S, progress_revision_key

REFRESH_PROGRESS_JOB = "refresh_progress_records"


def offset_minutes(moment: datetime) -> int:
    return int((moment.utcoffset() or timedelta()).total_seconds() // 60)


def local_time(moment: datetime, offset_min: int) -> datetime:
    """A stored UTC time back in the offset the phone sent."""
    return moment.astimezone(timezone(timedelta(minutes=offset_min)))


def set_values(upload: SetUpload) -> dict[str, Any]:
    return upload.model_dump(include=set(SET_FIELDS))


# The configured limits (`limits.workout`) are at or under the schema's ceilings, so the schema has already
# refused anything over a ceiling; these give the same 422 for the lower, configured value.


def set_problems(path: str, done: SetUpload, limits: WorkoutLimits) -> dict[str, Any]:
    problems: dict[str, Any] = {}
    if done.kg > limits.max_kg:
        problems[f"{path}.kg"] = field_problem(FieldError.TOO_LARGE, max=limits.max_kg)
    for name in ("reps", "auto_reps"):
        value = getattr(done, name)
        if value is not None and value > limits.max_reps:
            problems[f"{path}.{name}"] = field_problem(FieldError.TOO_LARGE, max=limits.max_reps)
    return problems


def check_workout_limits(upload: WorkoutUpload, limits: WorkoutLimits) -> None:
    problems: dict[str, Any] = {}
    if upload.duration_s > limits.max_duration_s:
        problems["duration_s"] = field_problem(FieldError.TOO_LARGE, max=limits.max_duration_s)
    if len(upload.exercises) > limits.max_exercises:
        problems["exercises"] = field_problem(FieldError.FIELD_INVALID, max=limits.max_exercises)
    for i, exercise in enumerate(upload.exercises):
        path = f"exercises[{i}].sets"
        if len(exercise.sets) > limits.max_sets_per_exercise:
            problems[path] = field_problem(FieldError.FIELD_INVALID, max=limits.max_sets_per_exercise)
        for j, done in enumerate(exercise.sets):
            problems |= set_problems(f"{path}[{j}]", done, limits)
    if problems:
        raise AppError(ErrorCode.VALIDATION_FAILED, fields=problems)


def check_set_limits(sets: Sequence[FlatSetUpload], limits: WorkoutLimits) -> None:
    problems: dict[str, Any] = {}
    for i, done in enumerate(sets):
        problems |= set_problems(f"[{i}]", done, limits)
    if problems:
        raise AppError(ErrorCode.VALIDATION_FAILED, fields=problems)


class WorkoutsService:
    def __init__(self, session: AsyncSession, queue: ArqRedis, meta: MetaService) -> None:
        self.session = session
        self.queue = queue
        self.meta = meta

    async def upload(
        self, user_id: uuid.UUID, client_uuid: uuid.UUID, upload: WorkoutUpload
    ) -> tuple[Workout, bool]:
        """C1. Returns the workout and whether it was new."""
        if upload.client_uuid != client_uuid:
            raise AppError(ErrorCode.CLIENT_UUID_MISMATCH)
        check_workout_limits(upload, (await self.meta.limits()).workout)
        await workouts.lock_progress(self.session, user_id)
        self.check_unique_sets(
            (f"exercises[{i}].sets[{j}].client_uuid", done.client_uuid)
            for i, exercise in enumerate(upload.exercises)
            for j, done in enumerate(exercise.sets)
        )
        ids = await self.exercise_ids(
            [(f"exercises[{i}].exercise_id", x.exercise_id) for i, x in enumerate(upload.exercises)]
        )
        values = {
            "client_uuid": client_uuid,
            "local_id": upload.id,
            "routine_ref": upload.routine_id,
            "name": upload.name,
            "started_at": upload.started_at,
            "tz_offset_min": offset_minutes(upload.started_at),
            "duration_s": upload.duration_s,
            "notes": upload.notes,
        }
        workout_id, received_at, created = await workouts.upsert_workout(self.session, user_id, values)
        blocks = [Block(ids[x.exercise_id], [set_values(s) for s in x.sets]) for x in upload.exercises]
        await workouts.replace_content(self.session, workout_id, blocks)
        summary = await self.heart_rate_of(user_id, client_uuid)
        await self.session.commit()
        await self.refresh_progress(user_id)
        workout = Workout(
            id=workout_id,
            client_uuid=client_uuid,
            local_id=upload.id,
            routine_id=upload.routine_id,
            name=upload.name,
            started_at=upload.started_at,
            duration_s=upload.duration_s,
            notes=upload.notes,
            exercises=[
                WorkoutExercise(exercise_id=x.exercise_id, sets=[Set(**set_values(s)) for s in x.sets])
                for x in upload.exercises
            ],
            heart_rate=summary,
            received_at=received_at,
        )
        return workout, created

    async def upload_sets(
        self, user_id: uuid.UUID, client_uuid: uuid.UUID, sets: Sequence[FlatSetUpload]
    ) -> SyncedSets:
        """C2: every set of the workout as a flat list. The exercises stay as C1 sent them: a set goes to the
        first exercise with its id (the phone never repeats an exercise in a workout), or to a new exercise at
        the end."""
        limits = (await self.meta.limits()).workout
        check_set_limits(sets, limits)
        await workouts.lock_progress(self.session, user_id)
        workout = await workouts.workout_for_update(self.session, user_id, client_uuid)
        if workout is None:
            raise AppError(ErrorCode.WORKOUT_NOT_SYNCED)
        self.check_unique_sets((f"[{i}].client_uuid", done.client_uuid) for i, done in enumerate(sets))
        ids = await self.exercise_ids(
            [(f"[{i}].exercise_id", done.exercise_id) for i, done in enumerate(sets)]
        )
        blocks = [
            Block(exercise_id, []) for exercise_id in await workouts.blocks_of(self.session, workout.id)
        ]
        first_block: dict[uuid.UUID, Block] = {}
        for block in blocks:
            first_block.setdefault(block.exercise_id, block)
        for i, done in enumerate(sets):
            exercise_id = ids[done.exercise_id]
            if exercise_id not in first_block:
                # The per-workout bounds of C1 (API.md §4.3) hold for the workout C2 leaves behind too.
                if len(blocks) == limits.max_exercises:
                    raise field_error(f"[{i}].exercise_id", FieldError.FIELD_INVALID)
                first_block[exercise_id] = Block(exercise_id, [])
                blocks.append(first_block[exercise_id])
            block_sets = first_block[exercise_id].sets
            if len(block_sets) == limits.max_sets_per_exercise:
                raise field_error(f"[{i}]", FieldError.FIELD_INVALID)
            block_sets.append(set_values(done))
        await workouts.replace_content(self.session, workout.id, blocks)
        synced = await self.synced(workout.id)
        await self.session.commit()
        await self.refresh_progress(user_id)
        return synced

    async def synced(self, workout_id: uuid.UUID) -> SyncedSets:
        set_ids = await workouts.set_ids(self.session, workout_id)
        return SyncedSets(
            workout_id=workout_id,
            sets=[SyncedSet(client_uuid=client_uuid, id=set_id) for client_uuid, set_id in set_ids],
        )

    async def synced_sets(self, user_id: uuid.UUID, client_uuid: uuid.UUID) -> SyncedSets | None:
        """C2's answer for a repeat, read back from the database (the replay cache holds no bodies)."""
        workout = await workouts.get_workout(self.session, user_id, client_uuid)
        return await self.synced(workout.id) if workout else None

    async def delete(self, user_id: uuid.UUID, client_uuid: uuid.UUID) -> None:
        """C3: also when it is already gone, so a retried deletion succeeds."""
        # Waits for a running records rebuild, which could otherwise insert a record for a set deleted here.
        await workouts.lock_progress(self.session, user_id)
        deleted = await workouts.delete_workout(self.session, user_id, client_uuid)
        # Its heart rate too, also one sent before the workout itself reached the server.
        await heart_rate.delete_one(self.session, user_id, "workout", workout_ref(client_uuid))
        await self.session.commit()
        if deleted:
            await self.refresh_progress(user_id)

    async def clear_auto_reps(self, user_id: uuid.UUID) -> None:
        """C4. Records don't use automatic counts, so nothing is rebuilt."""
        await workouts.clear_auto_reps(self.session, user_id)
        await self.session.commit()

    async def get(self, user_id: uuid.UUID, client_uuid: uuid.UUID) -> Workout:
        workout = await self.find(user_id, client_uuid)
        if workout is None:
            raise AppError(ErrorCode.NOT_FOUND)
        return workout

    async def find(self, user_id: uuid.UUID, client_uuid: uuid.UUID) -> Workout | None:
        workout = await workouts.get_workout(self.session, user_id, client_uuid)
        if workout is None:
            return None
        exercises: list[WorkoutExercise] = []
        position = None
        for row in await workouts.content_of(self.session, workout.id):
            if row.exercise_position != position:
                position = row.exercise_position
                exercises.append(WorkoutExercise(exercise_id=row.exercise_key, sets=[]))
            if row.set_id is not None:
                exercises[-1].sets.append(Set(**{name: getattr(row, name) for name in SET_FIELDS}))
        return Workout(
            id=workout.id,
            client_uuid=workout.client_uuid,
            local_id=workout.local_id,
            routine_id=workout.routine_ref,
            name=workout.name,
            started_at=local_time(workout.started_at, workout.tz_offset_min),
            duration_s=workout.duration_s,
            notes=workout.notes,
            exercises=exercises,
            heart_rate=await self.heart_rate_of(user_id, client_uuid),
            received_at=workout.received_at,
        )

    async def heart_rate_of(self, user_id: uuid.UUID, client_uuid: uuid.UUID) -> HeartRateSummary | None:
        """Found by the workout's client_uuid, so a summary sent before the workout is part of it."""
        row = await heart_rate.find(self.session, user_id, "workout", workout_ref(client_uuid))
        return summary_of(row) if row else None

    async def history(
        self, user_id: uuid.UUID, params: KeysetParams, start: datetime | None, end: datetime | None
    ) -> KeysetPage[WorkoutSummary]:
        rows = await workouts.history(self.session, user_id, params, start, end)
        items = [
            WorkoutSummary(
                id=row.id,
                client_uuid=row.client_uuid,
                source=row.source,
                name=row.name,
                started_at=local_time(row.started_at, row.tz_offset_min),
                duration_s=row.duration_s,
                exercise_count=row.exercise_count,
                set_count=row.set_count,
            )
            for row in rows.items
        ]
        return KeysetPage(items=items, next_cursor=rows.next_cursor)

    async def exercise_ids(self, keys: list[tuple[str, str]]) -> dict[str, uuid.UUID]:
        """`[(field path, catalogue key)]` → key → id; an unknown key is a 422 on its path."""
        ids = await workouts.exercise_ids(self.session, {key for _, key in keys})
        for path, key in keys:
            if key not in ids:
                raise field_error(path, FieldError.FIELD_INVALID)
        return ids

    @staticmethod
    def check_unique_sets(client_uuids: Iterable[tuple[str, uuid.UUID | None]]) -> None:
        """A set id twice in one body would make the bulk upsert touch one row twice."""
        seen: set[uuid.UUID] = set()
        for path, client_uuid in client_uuids:
            if client_uuid is None:
                continue
            if client_uuid in seen:
                raise field_error(path, FieldError.FIELD_INVALID)
            seen.add(client_uuid)

    async def refresh_progress(self, user_id: uuid.UUID) -> None:
        """After the commit, so the job sees the change. Each change queues a rebuild numbered by the person's
        revision counter; a job that finds a newer number skips, so a backlog collapses to its last job (a
        fixed arq job id would refuse the newest change while the previous job runs)."""
        key = progress_revision_key(user_id)
        async with self.queue.pipeline(transaction=True) as pipe:
            pipe.incr(key)
            pipe.expire(key, REVISION_TTL_S)
            revision, _ = await pipe.execute()
        await self.queue.enqueue_job(REFRESH_PROGRESS_JOB, str(user_id), revision)
