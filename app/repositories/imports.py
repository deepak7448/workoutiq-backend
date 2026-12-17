"""Workouts imported from the health app, always scoped to the owner's `user_id`."""

import uuid
from typing import Any

from fastapi_pagination.ext.sqlalchemy import apaginate
from sqlalchemy import (
    ARRAY,
    Boolean,
    ColumnElement,
    Row,
    Text,
    and_,
    any_,
    cast,
    delete,
    exists,
    func,
    literal_column,
    or_,
    select,
    text,
)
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


async def delete_one(
    session: AsyncSession, user_id: uuid.UUID, platform: str, record_id: str, heart_rate_ref: str
) -> None:
    """One import and its own heart rate (also when the import never arrived), plus the summary of the
    workout it was merged into."""
    # One at a time per person until commit: two imports of one workout deleted together would each still see
    # the other, and both leave the workout's summary.
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": f"imports:{user_id}"}
    )
    merged = await delete_imports(
        session,
        user_id,
        ImportedWorkout.source_platform == platform,
        ImportedWorkout.source_record_id == record_id,
    )
    await delete_heart_rate(session, user_id, merged, HeartRateSummary.subject_ref == heart_rate_ref)


async def delete_all(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Every import with its notes and merge choices, plus the heart rate that came from imports: the imports'
    own, and the summaries of the workouts they were merged into (sync_privacy.json `deletion_scopes`)."""
    merged = await delete_imports(session, user_id)
    await delete_heart_rate(session, user_id, merged)


async def delete_imports(session: AsyncSession, user_id: uuid.UUID, *which: ColumnElement[bool]) -> list[str]:
    """Returns the refs of the workouts they were merged into. Read from the deleted rows themselves, so a
    merge (C9) saved a moment before counts too."""
    query = (
        delete(ImportedWorkout)
        .where(ImportedWorkout.user_id == user_id, *which)
        .returning(ImportedWorkout.duplicate_choice, ImportedWorkout.overlaps_workout_client_uuid)
    )
    deleted = await session.execute(query)
    return [str(workout) for choice, workout in deleted if choice == "merge" and workout]


async def delete_heart_rate(
    session: AsyncSession, user_id: uuid.UUID, merged: list[str], *which: ColumnElement[bool]
) -> None:
    """The imports' own summaries (narrowed by `which`), and those of the `merged` workouts that no import
    left is merged into."""
    still_merged = exists().where(
        ImportedWorkout.user_id == user_id,
        ImportedWorkout.duplicate_choice == "merge",
        cast(ImportedWorkout.overlaps_workout_client_uuid, Text) == HeartRateSummary.subject_ref,
    )
    await session.execute(
        delete(HeartRateSummary).where(
            HeartRateSummary.user_id == user_id,
            or_(
                and_(HeartRateSummary.subject_kind == "imported", *which),
                and_(
                    HeartRateSummary.subject_kind == "workout",
                    HeartRateSummary.subject_ref == any_(cast(merged, ARRAY(Text))),
                    ~still_merged,
                ),
            ),
        )
    )
