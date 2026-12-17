"""Workouts imported from the health app (API.md C9, C5, `GET /v1/imported-workouts`). The server keeps what
the phone says: the import, the person's note and duplicate choice, and which logged workout it overlaps."""

import uuid
from typing import cast

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import field_error
from app.core.instants import local_time, offset_minutes
from app.core.messages import FieldError
from app.core.pagination import KeysetPage, KeysetParams
from app.models.imports import HeartRateSummary as SummaryRow
from app.models.imports import ImportedWorkout as ImportRow
from app.repositories import heart_rate, imports
from app.schemas.imports import DuplicateChoice, ImportedUpload, ImportedWorkout, ImportType, Platform
from app.services import rate_limit
from app.services.heart_rate import import_ref, summary_of
from app.services.meta import MetaService


def imported_of(row: ImportRow, summary: SummaryRow | None) -> ImportedWorkout:
    # The CHECK constraints keep the text columns to the schema's values.
    return ImportedWorkout(
        id=row.id,
        source_platform=cast(Platform, row.source_platform),
        source_record_id=row.source_record_id,
        type=cast(ImportType, row.type),
        started_at=local_time(row.started_at, row.tz_offset_min),
        duration_s=row.duration_s,
        recorded_by=row.recorded_by,
        note=row.note,
        duplicate_choice=cast(DuplicateChoice | None, row.duplicate_choice),
        overlaps_workout_client_uuid=row.overlaps_workout_client_uuid,
        heart_rate=summary_of(summary) if summary else None,
    )


class ImportsService:
    def __init__(self, session: AsyncSession, redis: Redis, meta: MetaService) -> None:
        self.session = session
        self.redis = redis
        self.meta = meta

    async def upload(
        self, user_id: uuid.UUID, platform: Platform, record_id: str, upload: ImportedUpload
    ) -> tuple[ImportedWorkout, bool]:
        """C9: create or replace. Returns the import and whether it was new."""
        limits = await self.meta.limits()
        # The schema's bound is the ceiling; this is the configured one (`limits.workout`).
        if upload.duration_s > limits.workout.max_duration_s:
            raise field_error("duration_s", FieldError.TOO_LARGE, max=limits.workout.max_duration_s)
        await rate_limit.count_health_upload(self.redis, user_id, limits.daily.health_uploads)
        values = {**upload.model_dump(), "tz_offset_min": offset_minutes(upload.started_at)}
        import_id, created = await imports.upsert(self.session, user_id, platform, record_id, values)
        summary = await heart_rate.find(self.session, user_id, "imported", import_ref(platform, record_id))
        await self.session.commit()
        imported = ImportedWorkout(
            id=import_id,
            source_platform=platform,
            source_record_id=record_id,
            heart_rate=summary_of(summary) if summary else None,
            **upload.model_dump(),
        )
        return imported, created

    async def list(self, user_id: uuid.UUID, params: KeysetParams) -> KeysetPage[ImportedWorkout]:
        rows = await imports.page(self.session, user_id, params)
        items = [imported_of(row, summary) for row, summary in rows.items]
        return KeysetPage(items=items, next_cursor=rows.next_cursor)

    async def delete_one(self, user_id: uuid.UUID, platform: Platform, record_id: str) -> None:
        """C10: one import, with the heart rate that came from it. Also when it is already gone."""
        await imports.delete_one(self.session, user_id, platform, record_id, import_ref(platform, record_id))
        await self.session.commit()

    async def delete_all(self, user_id: uuid.UUID) -> None:
        """C5: the imports, their notes and merge choices, and the heart rate that came from them."""
        await imports.delete_all(self.session, user_id)
        await self.session.commit()
