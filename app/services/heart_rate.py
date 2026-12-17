"""Heart-rate summaries (API.md C6, C7, C11, `GET /v1/me/heart-rate`): stored only while the person's "Save
heart rate to your account" switch is on (DECISIONS D-16), kept until the person or the account deletes
them."""

import re
import uuid
from typing import cast

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, field_error
from app.core.messages import ErrorCode, FieldError
from app.core.pagination import KeysetPage, KeysetParams
from app.models.auth import UserSettings
from app.models.imports import HeartRateSummary as SummaryRow
from app.repositories import heart_rate, users
from app.schemas.imports import IMPORT_REF_PATTERN, HeartRateKind, HeartRateUpload
from app.schemas.workouts import HeartRateSummary
from app.services import rate_limit
from app.services.meta import MetaService


def summary_of(row: SummaryRow) -> HeartRateSummary:
    return HeartRateSummary(
        kind=cast(HeartRateKind, row.subject_kind),  # the subject_kind CHECK keeps it to the two kinds
        ref=row.subject_ref,
        average_bpm=row.average_bpm,
        max_bpm=row.max_bpm,
        device=row.device_name,
    )


def workout_ref(client_uuid: uuid.UUID) -> str:
    """How a summary refers to its workout: the client_uuid in one spelling (`ABC…` and `abc…` are one)."""
    return str(client_uuid)


def import_ref(platform: str, record_id: str) -> str:
    """How a summary refers to its import (C6's `id`)."""
    return f"{platform}:{record_id}"


class HeartRateService:
    def __init__(self, session: AsyncSession, redis: Redis, meta: MetaService) -> None:
        self.session = session
        self.redis = redis
        self.meta = meta

    async def upload(
        self, user_id: uuid.UUID, kind: HeartRateKind, ref: str, upload: HeartRateUpload
    ) -> HeartRateSummary:
        """C6. A workout's summary may come before the workout (it is found by its client_uuid when read)."""
        ref = self.checked_ref(kind, ref)
        if not await users.switch_is_on(self.session, user_id, UserSettings.hr_to_account):
            raise AppError(ErrorCode.HR_SYNC_OFF)
        limits = await self.meta.limits()
        await rate_limit.count_health_upload(self.redis, user_id, limits.daily.health_uploads)
        values = {"average_bpm": upload.average_bpm, "max_bpm": upload.max_bpm, "device_name": upload.device}
        await heart_rate.upsert(self.session, user_id, kind, ref, values)
        await self.session.commit()
        return HeartRateSummary(kind=kind, ref=ref, **upload.model_dump())

    def checked_ref(self, kind: HeartRateKind, ref: str) -> str:
        return self.parse_workout_ref(ref) if kind == "workout" else self.check_import_ref(ref)

    @staticmethod
    def parse_workout_ref(ref: str) -> str:
        try:
            return workout_ref(uuid.UUID(ref))
        except ValueError:
            raise field_error("id", FieldError.FIELD_INVALID) from None

    @staticmethod
    def check_import_ref(ref: str) -> str:
        if not re.fullmatch(IMPORT_REF_PATTERN, ref):
            raise field_error("id", FieldError.FIELD_INVALID)
        return ref

    async def list(self, user_id: uuid.UUID, params: KeysetParams) -> KeysetPage[HeartRateSummary]:
        rows = await heart_rate.page(self.session, user_id, params)
        return KeysetPage(items=[summary_of(row) for row in rows.items], next_cursor=rows.next_cursor)

    async def delete_one(self, user_id: uuid.UUID, kind: HeartRateKind, ref: str) -> None:
        """C11: one summary. Also when it is already gone, and whatever the person's switch says."""
        await heart_rate.delete_one(self.session, user_id, kind, self.checked_ref(kind, ref))
        await self.session.commit()

    async def delete_all(self, user_id: uuid.UUID) -> None:
        """C7, and the switch turned off: every summary, the workouts' and the imports'."""
        await heart_rate.delete_all(self.session, user_id)
        await self.session.commit()
