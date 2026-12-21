"""Upload staging rows (`media_uploads`) and progress photos. The person's queries are scoped to the owner;
the upload worker reads a row by the id its job was given."""

import uuid
from collections.abc import Sequence
from typing import Any, Literal

from fastapi_pagination.ext.sqlalchemy import apaginate
from sqlalchemy import delete, func, select, text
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


async def lock_photo(session: AsyncSession, user_id: uuid.UUID, photo: uuid.UUID | Literal["avatar"]) -> None:
    """Starts and deletes of one photo run one at a time until the commit, also while it has no row to
    lock."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"photo:{user_id}:{photo}"},
    )


async def photo_upload(
    session: AsyncSession, user_id: uuid.UUID, client_uuid: uuid.UUID
) -> MediaUpload | None:
    """Locked until commit: waits for a worker saving this photo."""
    query = select(MediaUpload).where(MediaUpload.user_id == user_id, MediaUpload.client_uuid == client_uuid)
    return await session.scalar(query.with_for_update())


async def delete_upload(session: AsyncSession, upload_id: uuid.UUID) -> None:
    await session.execute(delete(MediaUpload).where(MediaUpload.id == upload_id))


async def delete_photo_upload(
    session: AsyncSession, user_id: uuid.UUID, client_uuid: uuid.UUID
) -> str | None:
    """Returns the staging key, if it was staged."""
    query = (
        delete(MediaUpload)
        .where(MediaUpload.user_id == user_id, MediaUpload.client_uuid == client_uuid)
        .returning(MediaUpload.staging_key)
    )
    return await session.scalar(query) or None


async def delete_avatar_uploads(session: AsyncSession, user_id: uuid.UUID) -> list[str]:
    """Returns the staging keys of those that were staged."""
    query = (
        delete(MediaUpload)
        .where(MediaUpload.user_id == user_id, MediaUpload.purpose == "profile_photo")
        .returning(MediaUpload.staging_key)
    )
    return [key for key in await session.scalars(query) if key]


async def photo_id(session: AsyncSession, user_id: uuid.UUID, client_uuid: uuid.UUID) -> uuid.UUID | None:
    query = select(ProgressPhoto.id).where(
        ProgressPhoto.user_id == user_id, ProgressPhoto.client_uuid == client_uuid
    )
    return await session.scalar(query)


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
    session: AsyncSession, user_id: uuid.UUID, client_uuid: uuid.UUID
) -> tuple[str, str] | None:
    """Returns the photo's object keys, None when it isn't the person's."""
    query = (
        delete(ProgressPhoto)
        .where(ProgressPhoto.user_id == user_id, ProgressPhoto.client_uuid == client_uuid)
        .returning(ProgressPhoto.object_key, ProgressPhoto.thumb_object_key)
    )
    row = (await session.execute(query)).first()
    return (row.object_key, row.thumb_object_key) if row else None
