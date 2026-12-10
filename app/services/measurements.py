"""Body measurements (API.md §11): one row per person and day; a write changes only the fields it sends."""

import uuid
from datetime import date

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import field_error
from app.core.messages import FieldError
from app.core.pagination import KeysetPage, KeysetParams
from app.models.body import BodyMeasurement as Row
from app.repositories import measurements as repo
from app.schemas.measurements import BodyMeasurement, MeasurementUpload


def measurement_of(row: Row) -> BodyMeasurement:
    return BodyMeasurement.model_validate(row, from_attributes=True)


class MeasurementsService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def save(self, user_id: uuid.UUID, upload: MeasurementUpload) -> tuple[BodyMeasurement, bool]:
        values = upload.model_dump(exclude_unset=True, exclude={"measured_on"})
        if not values:
            raise field_error("body", FieldError.FIELD_REQUIRED)
        try:
            row, created = await repo.save(self.session, user_id, upload.measured_on, values)
        except IntegrityError:
            # The row's CHECK: a day keeps at least one value (null clears one; DELETE removes the day).
            await self.session.rollback()
            raise field_error("body", FieldError.FIELD_REQUIRED) from None
        await self.session.commit()
        return measurement_of(row), created

    async def get(self, user_id: uuid.UUID, measured_on: date) -> BodyMeasurement | None:
        row = await repo.get(self.session, user_id, measured_on)
        return measurement_of(row) if row else None

    async def page(
        self, user_id: uuid.UUID, params: KeysetParams, first: date | None, last: date | None
    ) -> KeysetPage[BodyMeasurement]:
        rows = await repo.page(self.session, user_id, params, first, last)
        return KeysetPage(items=[measurement_of(row) for row in rows.items], next_cursor=rows.next_cursor)

    async def delete(self, user_id: uuid.UUID, measured_on: date) -> None:
        await repo.delete_day(self.session, user_id, measured_on)
        await self.session.commit()
