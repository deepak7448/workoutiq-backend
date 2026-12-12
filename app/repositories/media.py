"""Admin exercise media: each exercise's image and video slots and every file uploaded to them
(DATA_MODEL `exercise_media`, `media_files`)."""

import uuid
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.pagination import CataloguePage, CatalogueParams
from app.models.catalogue import Exercise, ExerciseMedia, MediaFile
from app.repositories.catalogue import page


def media_query() -> Select[Exercise]:
    """Live exercises (drafts too) with their slots and files: three queries for a whole page. Read fresh:
    a write answers with the saved row."""
    return (
        select(Exercise)
        .where(Exercise.archived_at.is_(None))
        .options(selectinload(Exercise.media).selectinload(ExerciseMedia.files))
        .execution_options(populate_existing=True)
    )


async def media_rows(session: AsyncSession, params: CatalogueParams) -> CataloguePage[Exercise]:
    return await page(session, media_query().order_by(Exercise.name, Exercise.key), params)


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
