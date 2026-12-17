"""Body measurements (API.md §11): one row per person and day, weight and tape measurements."""

import uuid
from datetime import date, datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, Field

from app.core.instants import LoggedDay

# Wide adult ranges that catch typos without judging bodies (the database CHECKs hold the same numbers).
WeightKg = Annotated[float, Field(ge=20, le=400), AfterValidator(lambda kg: round(kg, 2))]
TapeCm = Annotated[float, Field(ge=10, le=300), AfterValidator(lambda cm: round(cm, 1))]


class MeasurementUpload(BaseModel):
    """Only the fields sent are changed (null clears one), so a weight logged and a tape measurement logged on
    the same day both stay. At least one value is needed."""

    measured_on: LoggedDay
    weight_kg: WeightKg | None = None
    chest_cm: TapeCm | None = None
    waist_cm: TapeCm | None = None
    arm_cm: TapeCm | None = None
    thigh_cm: TapeCm | None = None
    hip_cm: TapeCm | None = None


class BodyMeasurement(BaseModel):
    id: uuid.UUID
    measured_on: date
    weight_kg: float | None
    chest_cm: float | None
    waist_cm: float | None
    arm_cm: float | None
    thigh_cm: float | None
    hip_cm: float | None
    updated_at: datetime
