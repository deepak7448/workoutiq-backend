"""A person's own exercises (API.md §7a). Unknown fields are ignored, like the sync bodies."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, ValidationInfo, field_validator

from app.core.errors import invalid_field
from app.core.messages import FieldError
from app.schemas.catalogue import ExerciseType, Key, OwnName

MAX_SECONDARY_MUSCLES = 10
Unit = Literal["reps", "time"]


class OwnExerciseUpload(BaseModel):
    """PUT /v1/me/exercises/{client_uuid}: the whole exercise (create or replace)."""

    name: OwnName
    equipment_id: Key  # from GET /v1/equipment
    # Compound and isolation count as strength training (volume, records, recovery), as in the catalogue.
    exercise_type: ExerciseType
    unit: Unit  # what a set's `reps` holds: reps, or seconds
    primary_muscle_id: Key
    secondary_muscle_ids: Annotated[list[Key], Field(max_length=MAX_SECONDARY_MUSCLES)] = []

    @field_validator("secondary_muscle_ids")
    @classmethod
    def each_muscle_once(cls, value: list[str], info: ValidationInfo) -> list[str]:
        muscles = [info.data.get("primary_muscle_id"), *value]
        if len(set(muscles)) != len(muscles):
            raise invalid_field(FieldError.FIELD_INVALID)
        return value


class OwnExercise(BaseModel):
    """`OwnExercise` in API.md §20."""

    id: str  # `custom:<client_uuid>`: what workouts, routines and favourites call it
    client_uuid: uuid.UUID
    name: str
    equipment_id: str
    exercise_type: ExerciseType
    unit: Unit
    primary_muscle_id: str
    secondary_muscle_ids: list[str]
    own: Literal[True] = True  # the person's own, not our content
    # Deleted, but a workout or routine still names it: show it there, not in pickers.
    deleted: bool
    updated_at: datetime
