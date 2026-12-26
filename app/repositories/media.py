"""Admin exercise media: each exercise's image and video slots and every file uploaded to them
(DATA_MODEL `exercise_media`, `media_files`)."""

import uuid
from typing import Any

from sqlalchemy import Row, Select, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.pagination import AdminPage
from app.models.catalogue import Exercise, ExerciseMedia, MediaFile
from app.repositories.admin_lists import offset_page, ordered
from app.schemas.admin_assets import MediaList


def media_query() -> Select[Exercise]:
    """Live exercises (drafts too) with their slots and files: three queries for a whole page. Read fresh:
    a write answers with the saved row."""
    return (
        select(Exercise)
        .where(Exercise.archived_at.is_(None))
        .options(selectinload(Exercise.media).selectinload(ExerciseMedia.files))
        .execution_options(populate_existing=True)
    )


def slot_status(kind: str) -> Any:
    """A slot's status as the admin shows it (an exercise made in the admin has no slot until an upload)."""
    status = select(ExerciseMedia.status).where(
        ExerciseMedia.exercise_id == Exercise.id, ExerciseMedia.kind == kind
    )
    return func.coalesce(status.scalar_subquery(), "pending")


async def media_rows(session: AsyncSession, params: MediaList) -> AdminPage[Exercise]:
    query = media_query()
    if params.q:
        query = query.where(Exercise.name.icontains(params.q, autoescape=True))
    if params.status:
        query = query.where(or_(slot_status("image") == params.status, slot_status("video") == params.status))
    sorts = {"name": Exercise.name, "image": slot_status("image"), "video": slot_status("video")}
    order = ordered(sorts[params.sort], Exercise.id, params.order == "desc")
    return await offset_page(session, query, order, params)


async def media_summary(session: AsyncSession) -> Row[int, int, int]:
    """(total, images ready, videos ready) over the rows `media_rows` lists, in one query."""
    query = select(
        func.count(),
        func.count().filter(slot_status("image") == "ready"),
        func.count().filter(slot_status("video") == "ready"),
    ).where(Exercise.archived_at.is_(None))
    return (await session.execute(query)).one()


async def media_row(session: AsyncSession, key: str) -> Exercise | None:
    return await session.scalar(media_query().where(Exercise.key == key))


async def exercise_id(session: AsyncSession, key: str) -> uuid.UUID | None:
    query = select(Exercise.id).where(Exercise.key == key, Exercise.archived_at.is_(None))
    return await session.scalar(query)


async def locked_slot(session: AsyncSession, exercise: uuid.UUID, kind: str) -> ExerciseMedia:
    """The slot, locked until commit (with its files). An exercise made in the admin has none yet: it is
    added here."""
    await session.execute(
        insert(ExerciseMedia)
        .values(exercise_id=exercise, kind=kind)
        .on_conflict_do_nothing(index_elements=["exercise_id", "kind"])
    )
    query = (
        select(ExerciseMedia)
        .where(ExerciseMedia.exercise_id == exercise, ExerciseMedia.kind == kind)
        .options(selectinload(ExerciseMedia.files))
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return (await session.scalars(query)).one()


async def add_file(session: AsyncSession, **values: Any) -> MediaFile:
    file = MediaFile(**values)
    session.add(file)
    await session.flush()
    return file
