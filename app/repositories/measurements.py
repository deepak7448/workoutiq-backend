"""Body measurements, always scoped to the owner."""

import uuid
from datetime import date
from typing import Any

from fastapi_pagination.ext.sqlalchemy import apaginate
from sqlalchemy import Boolean, delete, func, literal_column, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import KeysetPage, KeysetParams
from app.models.body import BodyMeasurement


async def save(
    session: AsyncSession, user_id: uuid.UUID, measured_on: date, values: dict[str, Any]
) -> tuple[BodyMeasurement, bool]:
    """Changes only the columns in `values` of that day's row, else adds the row. Returns (row, created).
    An UPDATE first: Postgres checks an INSERT's CHECKs before ON CONFLICT, so clearing one field of an
    existing day would fail as an upsert."""
    changed = await session.scalar(
        update(BodyMeasurement)
        .where(BodyMeasurement.user_id == user_id, BodyMeasurement.measured_on == measured_on)
        .values(**values, updated_at=func.now())
        .returning(BodyMeasurement)
        .execution_options(populate_existing=True)
    )
    if changed is not None:
        return changed, False
    new = insert(BodyMeasurement).values(user_id=user_id, measured_on=measured_on, **values)
    query = (
        # A concurrent first write of the same day lands here as the update.
        new.on_conflict_do_update(
            index_elements=["user_id", "measured_on"], set_={**values, "updated_at": func.now()}
        )
        .returning(BodyMeasurement, literal_column("xmax = 0", Boolean))
        .execution_options(populate_existing=True)
    )
    row, created = (await session.execute(query)).one()
    return row, created


async def get(session: AsyncSession, user_id: uuid.UUID, measured_on: date) -> BodyMeasurement | None:
    return await session.scalar(
        select(BodyMeasurement).where(
            BodyMeasurement.user_id == user_id, BodyMeasurement.measured_on == measured_on
        )
    )


async def page(
    session: AsyncSession, user_id: uuid.UUID, params: KeysetParams, first: date | None, last: date | None
) -> KeysetPage[BodyMeasurement]:
    """Newest first, keyset-paged on (measured_on, id)."""
    query = select(BodyMeasurement).where(BodyMeasurement.user_id == user_id)
    if first:
        query = query.where(BodyMeasurement.measured_on >= first)
    if last:
        query = query.where(BodyMeasurement.measured_on <= last)
    ordered = query.order_by(BodyMeasurement.measured_on.desc(), BodyMeasurement.id.desc())
    result: KeysetPage[BodyMeasurement] = await apaginate(session, ordered, params)
    return result


async def delete_day(session: AsyncSession, user_id: uuid.UUID, measured_on: date) -> None:
    await session.execute(
        delete(BodyMeasurement).where(
            BodyMeasurement.user_id == user_id, BodyMeasurement.measured_on == measured_on
        )
    )
