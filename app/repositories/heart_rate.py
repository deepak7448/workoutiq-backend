"""Heart-rate summaries, always scoped to the owner's `user_id`."""

import uuid
from collections.abc import Sequence
from typing import Any

from fastapi_pagination.ext.sqlalchemy import apaginate
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import KeysetPage, KeysetParams
from app.models.imports import HeartRateSummary


async def upsert(
    session: AsyncSession, user_id: uuid.UUID, kind: str, ref: str, values: dict[str, Any]
) -> None:
    new = insert(HeartRateSummary).values(user_id=user_id, subject_kind=kind, subject_ref=ref, **values)
    await session.execute(
        new.on_conflict_do_update(
            index_elements=["user_id", "subject_kind", "subject_ref"],
            set_={**values, "updated_at": func.now()},
        )
    )


async def find(session: AsyncSession, user_id: uuid.UUID, kind: str, ref: str) -> HeartRateSummary | None:
    query = select(HeartRateSummary).where(
        HeartRateSummary.user_id == user_id,
        HeartRateSummary.subject_kind == kind,
        HeartRateSummary.subject_ref == ref,
    )
    return await session.scalar(query)


async def find_many(
    session: AsyncSession, user_id: uuid.UUID, kind: str, refs: Sequence[str]
) -> Sequence[HeartRateSummary]:
    query = select(HeartRateSummary).where(
        HeartRateSummary.user_id == user_id,
        HeartRateSummary.subject_kind == kind,
        HeartRateSummary.subject_ref.in_(refs),
    )
    return (await session.scalars(query)).all()


async def page(
    session: AsyncSession, user_id: uuid.UUID, params: KeysetParams
) -> KeysetPage[HeartRateSummary]:
    """Newest first, keyset-paged on (created_at, id)."""
    query = (
        select(HeartRateSummary)
        .where(HeartRateSummary.user_id == user_id)
        .order_by(HeartRateSummary.created_at.desc(), HeartRateSummary.id.desc())
    )
    result: KeysetPage[HeartRateSummary] = await apaginate(session, query, params)
    return result


async def delete_one(session: AsyncSession, user_id: uuid.UUID, kind: str, ref: str) -> None:
    await session.execute(
        delete(HeartRateSummary).where(
            HeartRateSummary.user_id == user_id,
            HeartRateSummary.subject_kind == kind,
            HeartRateSummary.subject_ref == ref,
        )
    )


async def delete_all(session: AsyncSession, user_id: uuid.UUID) -> None:
    await session.execute(delete(HeartRateSummary).where(HeartRateSummary.user_id == user_id))
