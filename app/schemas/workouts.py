"""The phone's workout sync bodies and the workout responses (API.md §4.2, §4.3, §20).

The bounds are wider than anything the app can save (API.md §4.3), so a saved workout is never refused.
Unknown fields are ignored, so a newer phone can add fields."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field, ValidationInfo, field_validator

from app.core.errors import invalid_field
from app.core.instants import Instant
from app.core.messages import FieldError
from app.schemas.catalogue import Ref

# Ceilings, also the database's CHECKs. The limits in force are `configuration` `limits.workout` (at or under
# these; checked in WorkoutsService), so the admin can lower them without a deploy.
MAX_KG = 1000
MAX_REPS = 3600  # seconds for timed sets; an hour is a safe ceiling
MAX_DURATION_S = 86_400
MAX_EXERCISES = 60
MAX_SETS_PER_EXERCISE = 100
# Clock skew allowance for started_at.
MAX_FUTURE = timedelta(hours=24)
NO_NUL = r"^[^\x00]*$"  # Postgres text refuses NUL

Method = Literal["manual", "camera", "imu", "watch", "fused"]
LocalText = Annotated[str, Field(max_length=64, pattern=NO_NUL)]
Reps = Annotated[int, Field(ge=0, le=MAX_REPS)]
# Rounded to the columns' precision here, so the response matches what is stored.
Kg = Annotated[float, Field(ge=0, le=MAX_KG), AfterValidator(lambda kg: round(kg, 2))]
# Exercises of one routine or workout with the same number are one superset. Only the range is checked: the
# phone owns the grouping, and a sync route never refuses a workout over it.
Superset = Annotated[int, Field(ge=1, le=50)]
Confidence = Annotated[float, Field(ge=0, le=1), AfterValidator(lambda value: round(value, 3))]


class SetUpload(BaseModel):
    # Declared first so the validators below can read it.
    done: bool
    # The phone makes one when a set is logged, so a skipped set may have none.
    client_uuid: uuid.UUID | None = None
    kg: Kg
    # Validated when missing too: a logged set must have reps.
    reps: Reps | None = Field(None, validate_default=True)
    method: Method = "manual"
    confidence: Confidence | None = None
    corrected: bool = False
    auto_reps: Reps | None = None

    @field_validator("client_uuid")
    @classmethod
    def logged_set_has_client_uuid(cls, value: uuid.UUID | None, info: ValidationInfo) -> uuid.UUID | None:
        if value is None and info.data.get("done"):
            raise invalid_field(FieldError.FIELD_REQUIRED)
        return value

    @field_validator("reps")
    @classmethod
    def reps_only_when_done(cls, value: int | None, info: ValidationInfo) -> int | None:
        done = info.data.get("done")
        if done and value is None:
            raise invalid_field(FieldError.FIELD_REQUIRED)
        if done is False and value is not None:
            raise invalid_field(FieldError.FIELD_INVALID)
        return value


class FlatSetUpload(SetUpload):
    """One row of `PUT /v1/workouts/{client_uuid}/sets`: a set with its exercise."""

    exercise_id: Ref


class ExerciseUpload(BaseModel):
    exercise_id: Ref  # a catalogue key or `custom:<uuid>`
    sets: list[SetUpload] = Field(default_factory=list, max_length=MAX_SETS_PER_EXERCISE)
    superset: Superset | None = None


def check_not_far_future(started_at: datetime) -> datetime:
    if started_at > datetime.now(UTC) + MAX_FUTURE:
        raise invalid_field(FieldError.FIELD_INVALID)
    return started_at


class WorkoutUpload(BaseModel):
    id: LocalText | None = None  # the phone's own id
    client_uuid: uuid.UUID
    routine_id: LocalText | None = None
    name: Annotated[str, Field(min_length=1, max_length=80, pattern=NO_NUL)]
    started_at: Annotated[Instant, AfterValidator(check_not_far_future)]
    duration_s: Annotated[int, Field(ge=1, le=MAX_DURATION_S)]
    notes: Annotated[str, Field(max_length=2000, pattern=NO_NUL)] | None = None
    exercises: list[ExerciseUpload] = Field(default_factory=list, max_length=MAX_EXERCISES)


MAX_FLAT_SETS = MAX_EXERCISES * MAX_SETS_PER_EXERCISE


class Set(BaseModel):
    client_uuid: uuid.UUID | None
    kg: float
    reps: int | None
    done: bool
    method: Method
    confidence: float | None
    corrected: bool
    auto_reps: int | None


class WorkoutExercise(BaseModel):
    exercise_id: str
    sets: list[Set]
    superset: int | None


class HeartRateSummary(BaseModel):
    """A workout's or an import's average and highest heart rate (data only, no zones or judgement)."""

    kind: Literal["workout", "imported"]
    ref: str  # the workout's client_uuid, or the health app's record id
    average_bpm: int
    max_bpm: int
    device: str | None


class Workout(BaseModel):
    id: uuid.UUID  # the server's id; the phone keeps it as serverId
    client_uuid: uuid.UUID
    local_id: str | None
    routine_id: str | None
    name: str
    started_at: datetime  # with the offset the phone sent
    duration_s: int
    notes: str | None
    exercises: list[WorkoutExercise]
    heart_rate: HeartRateSummary | None  # only while "Save heart rate to your account" is on
    received_at: datetime


class SyncedSet(BaseModel):
    client_uuid: uuid.UUID | None
    id: uuid.UUID


class SyncedSets(BaseModel):
    workout_id: uuid.UUID
    sets: list[SyncedSet]


class WorkoutSummary(BaseModel):
    id: uuid.UUID
    client_uuid: uuid.UUID | None  # imported workouts (phase 4a) have none
    source: Literal["app", "imported"]
    name: str
    started_at: datetime
    duration_s: int
    exercise_count: int
    set_count: int  # done sets
