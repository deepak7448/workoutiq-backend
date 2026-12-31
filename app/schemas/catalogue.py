"""Public catalogue responses (API.md §6, §7 programs, §10 foods, §20). `id` is always the readable key."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

from app.core.own_refs import OWN_PREFIX, UUID_PATTERN

Difficulty = Literal["beginner", "intermediate", "advanced"]
ExerciseType = Literal["compound", "isolation", "stretching", "cardio"]
Role = Literal["primary", "secondary"]
MediaStatus = Literal["pending", "ready", "failed"]
# Catalogue ids are the seed's snake_case keys. The pattern also keeps out NUL, which Postgres text refuses.
KEY_PATTERN = r"^[a-z0-9_]+$"
KEY_MAX_LENGTH = 64
Key = Annotated[str, Field(max_length=KEY_MAX_LENGTH, pattern=KEY_PATTERN)]
# Where a person's own food or exercise may stand in for a catalogue one: `custom:<uuid>` (API.md §7a, §10a).
REF_PATTERN = rf"^(?:[a-z0-9_]+|{OWN_PREFIX}{UUID_PATTERN})$"
Ref = Annotated[str, Field(max_length=KEY_MAX_LENGTH, pattern=REF_PATTERN)]
# The name a person gives their own food or exercise: trimmed, so it is never blank.
OwnName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80, pattern=r"^[^\x00]+$")
]
SearchText = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[^\x00]+$")]


class MuscleGroup(BaseModel):
    id: str
    display_name: str
    group_word: str
    order: int
    # The glyph, described for whoever draws it (English only), and its screen-reader label. Null on a group
    # made in the admin.
    icon: str | None
    icon_label: str | None


class Muscle(BaseModel):
    id: str
    display_name: str
    common_name: str
    group: str
    location: str
    primary_function: str
    secondary_function: str | None
    related: list[str]
    layer: Literal["superficial", "deep"]
    views: list[str]


class Equipment(BaseModel):
    id: str
    display_name: str


class WorkoutCategory(BaseModel):
    id: str
    name: str
    description: str
    level: str
    days_per_week: int
    equipment_note: str


class ExerciseCard(BaseModel):
    id: str
    name: str
    category: str
    difficulty: Difficulty
    exercise_type: ExerciseType
    equipment_ids: list[str]
    primary_muscles: list[str]
    # No invented media: null until a real file is uploaded (phase 9).
    thumbnail_url: str | None
    media_status: MediaStatus


class MuscleExercise(ExerciseCard):
    role: Role


class ExerciseMuscleRole(BaseModel):
    id: str
    role: Role


class MediaSlot(BaseModel):
    status: MediaStatus
    url: str | None


class ExerciseMedia(BaseModel):
    image: MediaSlot
    video: MediaSlot


class Exercise(ExerciseCard):
    # The seed's URL-style name (`flat-bench-press`); `id` stays the key.
    slug: str
    description: str
    starting_position: str
    movement_steps: list[str]
    breathing: str
    common_mistakes: list[str]
    safety: list[str]
    recommended_sets: str
    recommended_reps: str
    recommended_rest: str
    equipment_match: Literal["all", "any"]
    unlisted_equipment: str | None
    muscles: list[ExerciseMuscleRole]
    media: ExerciseMedia
    similar: list[str]


class ExerciseFilters(BaseModel):
    """Query parameters of `GET /v1/exercises` (spec §10 filters)."""

    q: SearchText | None = None
    muscle: Key | None = None
    # Exercises with a primary muscle in this muscle group.
    group: Key | None = None
    equipment: Key | None = None
    difficulty: Difficulty | None = None
    category: Key | None = None
    type: ExerciseType | None = None


class MuscleFilters(BaseModel):
    q: SearchText | None = None
    group: Key | None = None
    view: Literal["front", "back", "left", "right"] | None = None


class ProgramCard(BaseModel):
    """Catalogue programs always have a category, level, days and description (a DB CHECK)."""

    id: str
    name: str
    category_id: str
    level: str
    weeks: int | None
    days_per_week: int
    access: Literal["free", "premium"]
    description: str


class ProgramFilters(BaseModel):
    category: Key | None = None
    level: Key | None = None
    access: Literal["free", "premium"] | None = None


class RoutineExercise(BaseModel):
    exercise_id: str
    sets: int
    reps: str
    rest_s: int
    notes: str | None


class Routine(BaseModel):
    id: str
    name: str
    focus: str
    estimated_minutes: int
    exercises: list[RoutineExercise]


class ScheduleDay(BaseModel):
    day: str
    routine_id: str | None


class Program(ProgramCard):
    schedule: list[ScheduleDay]
    routines: list[Routine]


class Per100g(BaseModel):
    kcal: float
    protein_g: float
    carbs_g: float
    fat_g: float


class Portion(BaseModel):
    id: str
    label: str
    grams: float
    approx: bool
    # Where the gram weight comes from, and a caveat when there is one.
    basis: str
    flag: str | None


class Food(BaseModel):
    id: str
    display_name: str
    diet_tags: list[str]
    category: str
    state: str
    per_100g: Per100g
    portions: list[Portion]
    # Always true: nutrition values are estimates and are labelled as such.
    estimate: bool
    source: str
    note: str | None
    flag: str | None


class FoodFilters(BaseModel):
    q: SearchText | None = None
    diet: Literal["veg", "vegan", "egg", "non_veg"] | None = None
    category: Key | None = None


class MealItem(BaseModel):
    food_id: str
    portion_id: str
    quantity: float


class MealPlan(BaseModel):
    id: str
    name: str
    diet_type: str
    modifiers: list[str]
    # Sample days, not prescriptions.
    sample: bool
    meals: dict[str, list[MealItem]]


class CatalogMeta(BaseModel):
    catalog_version: int
    updated_at: datetime | None


# --- the snapshot (GET /v1/catalog): the phone's bundled seed files, field for field ---


class CatalogExercise(BaseModel):
    """One row of exercises.json."""

    id: str
    name: str
    slug: str
    category: str
    description: str
    difficulty: Difficulty
    exercise_type: ExerciseType
    equipment_ids: list[str]
    equipment_match: Literal["all", "any"]
    unlisted_equipment: str | None
    starting_position: str
    movement_steps: list[str]
    breathing: str
    common_mistakes: list[str]
    safety: list[str]
    recommended_sets: str
    recommended_reps: str
    recommended_rest: str
    # No invented media: the phone shows its own pictures, so no thumbnail.
    thumbnail: str | None
    # `/api/v1/exercises/{id}/video?v={version}` when the video slot is ready, else null.
    media: str | None
    media_status: MediaStatus


class CatalogMapping(BaseModel):
    """One row of exercise_muscles.json."""

    exercise_id: str
    muscle_id: str
    role: Role


class CatalogSnapshot(BaseModel):
    """The whole published catalogue; each list is the seed file of the same name."""

    catalog_version: int
    # Always English. The phone checks it matches the language it asked for.
    lang: Literal["en"] = "en"
    muscles: list[Muscle]
    muscle_groups: list[MuscleGroup]
    exercises: list[CatalogExercise]
    exercise_muscles: list[CatalogMapping]
    equipment: list[Equipment]
    workout_categories: list[WorkoutCategory]
