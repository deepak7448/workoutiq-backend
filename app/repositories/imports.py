"""Workouts imported from the health app, always scoped to the owner's `user_id`."""

import uuid
from typing import Any

from fastapi_pagination.ext.sqlalchemy import apaginate
from sqlalchemy import Boolean, Row, Text, and_, cast, delete, func, literal_column, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import KeysetPage, KeysetParams
from app.models.imports import HeartRateSummary, ImportedWorkout

# An import's own heart rate: same person, kind `imported`, ref "{platform}:{record id}" (the unique key's
# columns; services/heart_rate.import_ref).
OWN_HEART_RATE = and_(
    HeartRateSummary.user_id == ImportedWorkout.user_id,
    HeartRateSummary.subject_kind == "imported",
    HeartRateSummary.subject_ref == ImportedWorkout.source_platform + ":" + ImportedWorkout.source_record_id,
)


async def upsert(
    session: AsyncSession, user_id: uuid.UUID, platform: str, record_id: str, values: dict[str, Any]
) -> tuple[uuid.UUID, bool]:
    """Create or replace by (user_id, platform, record id). Returns (id, created)."""
    new = insert(ImportedWorkout).values(
        user_id=user_id, source_platform=platform, source_record_id=record_id, **values
    )
    query = new.on_conflict_do_update(
        index_elements=["user_id", "source_platform", "source_record_id"],
        set_={**values, "updated_at": func.now()},
    ).returning(ImportedWorkout.id, literal_column("xmax = 0", Boolean))
    import_id, created = (await session.execute(query)).one()
    return import_id, created


ImportWithHeartRate = Row[ImportedWorkout, HeartRateSummary | None]


async def page(
    session: AsyncSession, user_id: uuid.UUID, params: KeysetParams
) -> KeysetPage[ImportWithHeartRate]:
    """Every import with its heart rate (if stored), newest first, keyset-paged on (started_at, id)."""
    query = (
        select(ImportedWorkout, HeartRateSummary)
        .outerjoin(HeartRateSummary, OWN_HEART_RATE)
        .where(ImportedWorkout.user_id == user_id)
        .order_by(ImportedWorkout.started_at.desc(), ImportedWorkout.id.desc())
    )
    result: KeysetPage[ImportWithHeartRate] = await apaginate(session, query, params)
    return result


async def delete_all(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Every import with its notes and merge choices, plus the heart rate that came from imports: the imports'
    own, and the summaries of the workouts they were merged into (sync_privacy.json `deletion_scopes`)."""
    merged_into = select(cast(ImportedWorkout.overlaps_workout_client_uuid, Text)).where(
        ImportedWorkout.user_id == user_id, ImportedWorkout.duplicate_choice == "merge"
    )
    await session.execute(
        delete(HeartRateSummary).where(
            HeartRateSummary.user_id == user_id,
            or_(
                HeartRateSummary.subject_kind == "imported",
                and_(
                    HeartRateSummary.subject_kind == "workout", HeartRateSummary.subject_ref.in_(merged_into)
                ),
            ),
        )
    )
    await session.execute(delete(ImportedWorkout).where(ImportedWorkout.user_id == user_id))
