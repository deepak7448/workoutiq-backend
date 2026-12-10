"""Workouts imported from the health app and heart-rate summaries: the phone's bodies (API.md §4.2) and the
import response (§20). Like the workout bodies, unknown fields are ignored."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field, ValidationInfo, field_validator

from app.core.errors import invalid_field
from app.core.instants import Instant
from app.core.messages import FieldError
from app.models.imports import MAX_BPM, MIN_BPM
from app.schemas.workouts import MAX_DURATION_S, NO_NUL, HeartRateSummary, check_not_far_future

Platform = Literal["health_connect", "healthkit"]
ImportType = Literal["strength_training", "walking", "other"]
DuplicateChoice = Literal["merge", "keep_both"]
HeartRateKind = Literal["workout", "imported"]
# A health app's record id in a path (Health Connect and HealthKit use UUID strings): printable ASCII, no
# spaces or slashes, so it is always one path segment.
RECORD_ID_CHARS = r"[!-.0-~]{1,255}"
RECORD_ID_PATTERN = rf"^{RECORD_ID_CHARS}$"
# C6's `id` for an import is "{platform}:{record id}": the same record id on two platforms is two summaries.
IMPORT_REF_PATTERN = rf"^(?:health_connect|healthkit):{RECORD_ID_CHARS}$"
MAX_HEART_RATE_REF = len("health_connect:") + 255
# Bluetooth's own limit for a device name, so the phone can never be refused one.
MAX_DEVICE_NAME = 248

Bpm = Annotated[int, Field(ge=MIN_BPM, le=MAX_BPM)]


class HeartRateUpload(BaseModel):
    """C6, the phone's `HeartRateSummary.toJson()`."""

    average_bpm: Bpm
    max_bpm: Bpm
    device: Annotated[str, Field(max_length=MAX_DEVICE_NAME, pattern=NO_NUL)] | None = None

    @field_validator("max_bpm")
    @classmethod
    def not_below_average(cls, value: int, info: ValidationInfo) -> int:
        average = info.data.get("average_bpm")
        if average is not None and value < average:
            raise invalid_field(FieldError.FIELD_INVALID)
        return value


class ImportedUpload(BaseModel):
    """C9. The health app's record is identified by the path; heart rate goes separately (C6), under the
    person's switch."""

    type: ImportType
    started_at: Annotated[Instant, AfterValidator(check_not_far_future)]
    duration_s: Annotated[int, Field(ge=1, le=MAX_DURATION_S)]
    recorded_by: Annotated[str, Field(max_length=120, pattern=NO_NUL)] | None = None
    note: Annotated[str, Field(max_length=500, pattern=NO_NUL)] | None = None
    duplicate_choice: DuplicateChoice | None = None
    overlaps_workout_client_uuid: uuid.UUID | None = None


class ImportedWorkout(BaseModel):
    id: uuid.UUID  # the server's id
    source_platform: Platform
    source_record_id: str
    type: ImportType
    started_at: datetime  # with the offset the phone sent
    duration_s: int
    recorded_by: str | None
    note: str | None
    duplicate_choice: DuplicateChoice | None
    overlaps_workout_client_uuid: uuid.UUID | None
    heart_rate: HeartRateSummary | None
