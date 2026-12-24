"""A person's own exercises (API.md §7a): created or replaced whole by the phone's id, like a routine. They
count in progress, records and recovery like catalogue ones, by the type and muscles the person chose."""

import uuid

from arq.connections import ArqRedis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import field_error
from app.core.messages import FieldError
from app.core.own_refs import own_ref
from app.models.catalogue import AnatomicalMuscle, Equipment
from app.models.workouts import UserExercise
from app.repositories import own_exercises as repo
from app.schemas.own_exercises import OwnExercise, OwnExerciseUpload
from app.services.meta import MetaService
from app.services.progress import queue_records_rebuild


def own_exercise_of(row: UserExercise) -> OwnExercise:
    return OwnExercise(
        id=own_ref(row.client_uuid),
        client_uuid=row.client_uuid,
        name=row.name,
        equipment_id=row.equipment.key,
        exercise_type=row.exercise_type,
        unit=row.unit,
        primary_muscle_id=next(m.muscle.key for m in row.muscles if m.role == "primary"),
        secondary_muscle_ids=[m.muscle.key for m in row.muscles if m.role == "secondary"],
        deleted=row.deleted_at is not None,
        updated_at=row.updated_at,
    )


class OwnExercisesService:
    def __init__(self, session: AsyncSession, queue: ArqRedis, meta: MetaService) -> None:
        self.session = session
        self.queue = queue
        self.meta = meta

    async def own_exercises(self, user_id: uuid.UUID) -> list[OwnExercise]:
        return [own_exercise_of(row) for row in await repo.own_exercises(self.session, user_id)]

    async def save(
        self, user_id: uuid.UUID, client_uuid: uuid.UUID, upload: OwnExerciseUpload
    ) -> tuple[OwnExercise, bool]:
        """Create or replace. Returns (exercise, created). A new one (or a deleted one sent again) may be
        refused past `own_items.max_exercises`; replacing a kept one always works."""
        await repo.lock_own_exercises(self.session, user_id)
        await self.check_room(user_id, client_uuid)
        equipment = await repo.catalogue_ids(self.session, Equipment, {upload.equipment_id})
        if not equipment:
            raise field_error("equipment_id", FieldError.FIELD_INVALID)
        muscles = await self.muscles(upload)
        values = {
            "name": upload.name,
            "equipment_id": equipment[upload.equipment_id],
            "exercise_type": upload.exercise_type,
            "unit": upload.unit,
        }
        exercise_id, created = await repo.save(self.session, user_id, client_uuid, values)
        await repo.replace_muscles(self.session, exercise_id, muscles)
        row = await repo.own_exercise(self.session, user_id, client_uuid)
        await self.session.commit()
        if not created:  # its type may have changed, and with it what makes a record
            await queue_records_rebuild(self.queue, user_id)
        return own_exercise_of(row), created

    async def check_room(self, user_id: uuid.UUID, client_uuid: uuid.UUID) -> None:
        if await repo.is_live(self.session, user_id, client_uuid):
            return
        most = (await self.meta.own_items()).max_exercises
        if await repo.live_count(self.session, user_id) >= most:
            raise field_error("exercises", FieldError.TOO_LARGE, max=most)

    async def muscles(self, upload: OwnExerciseUpload) -> list[tuple[uuid.UUID, str]]:
        """[(muscle id, role)], the primary first; an unknown muscle is a 422 on its path."""
        named = [("primary_muscle_id", upload.primary_muscle_id, "primary")] + [
            (f"secondary_muscle_ids[{i}]", key, "secondary")
            for i, key in enumerate(upload.secondary_muscle_ids)
        ]
        ids = await repo.catalogue_ids(self.session, AnatomicalMuscle, {key for _, key, _ in named})
        for path, key, _ in named:
            if key not in ids:
                raise field_error(path, FieldError.FIELD_INVALID)
        return [(ids[key], role) for _, key, role in named]

    async def delete(self, user_id: uuid.UUID, client_uuid: uuid.UUID) -> None:
        """Also when it is already gone. One a workout or routine still names is only marked deleted."""
        await repo.delete_own(self.session, user_id, client_uuid)
        await self.session.commit()
