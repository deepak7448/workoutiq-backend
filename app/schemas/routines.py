"""The person's custom routines (API.md §7): the phone's `Routine.toJson()` for a custom routine. Unknown
fields are ignored, like the sync bodies."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field

from app.core.errors import invalid_field
from app.core.instants import Instant
from app.core.messages import FieldError
from app.schemas.catalogue import Key, Ref
from app.schemas.workouts import MAX_EXERCISES, NO_NUL, Kg, Superset

# The phone's own ids ("custom_my_arm_day", "fl_1", a UUID): printable ASCII without spaces or slashes, so
# always one path segment.
CLIENT_ID_PATTERN = r"^[!-.0-~]{1,64}$"

Weekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def unique_days(days: list[Weekday]) -> list[Weekday]:
    if len(set(days)) != len(days):
        raise invalid_field(FieldError.FIELD_INVALID)
    return days


class RoutineExerciseUpload(BaseModel):
    exercise_id: Ref  # a catalogue key or `custom:<uuid>`
    sets: Annotated[int, Field(ge=1, le=20)]
    # Free text as the phone writes it, ranges included ("20-45 s" with an en dash).
    reps: Annotated[str, Field(min_length=1, max_length=40, pattern=NO_NUL)]
    rest_s: Annotated[int, Field(ge=0, le=900)]
    notes: Annotated[str, Field(max_length=200, pattern=NO_NUL)] | None = None
    kg: Kg | None = None
    superset: Superset | None = None


class RoutineUpload(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=80, pattern=NO_NUL)]
    focus: Annotated[str, Field(max_length=60, pattern=NO_NUL)] = ""
    estimated_minutes: Annotated[int, Field(ge=1, le=600)]
    # Scheduled weekdays (the phone's `days`; progress.json consistency counts them).
    days: Annotated[list[Weekday], Field(max_length=7), AfterValidator(unique_days)] = []
    # The program routine this one was copied from ("Save as my routine").
    source_routine_id: Key | None = None
    # When the person made it on the phone (consistency counts a routine from that week on); now if missing.
    created_at: Instant | None = None
    exercises: Annotated[list[RoutineExerciseUpload], Field(min_length=1, max_length=MAX_EXERCISES)]


class CustomRoutineExercise(BaseModel):
    exercise_id: str
    sets: int
    reps: str
    rest_s: int
    notes: str | None
    kg: float | None
    superset: int | None


class CustomRoutine(BaseModel):
    id: str  # the phone's id (the path's client_id)
    name: str
    focus: str
    estimated_minutes: int
    days: list[Weekday]
    source_routine_id: str | None
    created_at: datetime
    updated_at: datetime  # the server's time of the last save
    exercises: list[CustomRoutineExercise]
