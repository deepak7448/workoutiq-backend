"""Upload staging rows (`media_uploads`) and progress photos. The person's queries are scoped to the owner;
the upload worker reads a row by the id its job was given."""

import uuid
from collections.abc import Sequence
from typing import Any

from fastapi_pagination.ext.sqlalchemy import apaginate
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import KeysetPage, KeysetParams
from app.models.body import ProgressPhoto
from app.models.catalogue import MediaUpload


async def add_upload(session: AsyncSession, **values: Any) -> MediaUpload:
    upload = MediaUpload(**values)
    session.add(upload)
    await session.flush()
    return upload


async def upload(
    session: AsyncSession,
    user_id: uuid.UUID,
    upload_id: uuid.UUID,
    purposes: Sequence[str],
    lock: bool = False,
) -> MediaUpload | None:
    """The person's own staging row of one of these purposes (another person's is simply not found)."""
    query = select(MediaUpload).where(
        MediaUpload.user_id == user_id, MediaUpload.id == upload_id, MediaUpload.purpose.in_(purposes)
    )
    if lock:
        query = query.with_for_update()
    return await session.scalar(query)


async def upload_for_worker(session: AsyncSession, upload_id: uuid.UUID, lock: bool) -> MediaUpload | None:
    """Fresh from the database; with `lock`, locked until commit, so a repeated job waits and then sees the
    row already done."""
    query = select(MediaUpload).where(MediaUpload.id == upload_id)
    if lock:
        query = query.with_for_update()
    return await session.scalar(query.execution_options(populate_existing=True))


async def add_photo(session: AsyncSession, **values: Any) -> None:
    session.add(ProgressPhoto(**values))
    await session.flush()


async def photo_count(session: AsyncSession, user_id: uuid.UUID) -> int:
    query = select(func.count()).select_from(ProgressPhoto).where(ProgressPhoto.user_id == user_id)
    return (await session.execute(query)).scalar_one()


async def photos(
    session: AsyncSession, user_id: uuid.UUID, params: KeysetParams
) -> KeysetPage[ProgressPhoto]:
    """Newest first, keyset-paged on (taken_on, id)."""
    query = (
        select(ProgressPhoto)
        .where(ProgressPhoto.user_id == user_id)
        .order_by(ProgressPhoto.taken_on.desc(), ProgressPhoto.id.desc())
    )
    page: KeysetPage[ProgressPhoto] = await apaginate(session, query, params)
    return page


async def delete_photo(
    session: AsyncSession, user_id: uuid.UUID, photo_id: uuid.UUID
) -> tuple[str, str] | None:
    """Returns the photo's object keys, None when it isn't the person's."""
    query = (
        delete(ProgressPhoto)
        .where(ProgressPhoto.user_id == user_id, ProgressPhoto.id == photo_id)
        .returning(ProgressPhoto.object_key, ProgressPhoto.thumb_object_key)
    )
    row = (await session.execute(query)).first()
    return (row.object_key, row.thumb_object_key) if row else None
