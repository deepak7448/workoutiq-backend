"""One Pydantic model per seed file (fitzone-design/data), with the database's limits, so a bad value fails
here with its file and id instead of halfway through the load. Fields the server doesn't store are ignored."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Key = Annotated[str, Field(pattern=r"^[a-z0-9_]+$")]
Weekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
Meal = Literal["breakfast", "lunch", "snack", "dinner"]


class Row(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class MuscleGroupIn(Row):
    id: Key
    display_name: str = Field(max_length=60)
    group_word: str = Field(max_length=40)
    order: int


class MuscleIn(Row):
    id: Key
    display_name: str = Field(max_length=120)
    common_name: str = Field(max_length=120)
    group: Key
    location: str = Field(max_length=600)
    primary_function: str = Field(max_length=600)
    secondary_function: str | None = Field(max_length=600)
    related: list[Key]
    layer: Literal["superficial", "deep"]
    views: list[Literal["front", "back", "left", "right"]]


class EquipmentIn(Row):
    id: Key
    display_name: str = Field(max_length=60)


class WorkoutCategoryIn(Row):
    id: Key
    name: str = Field(max_length=60)
    description: str = Field(max_length=300)
    level: str
    days_per_week: int
    equipment_note: str = Field(max_length=200)


class ExerciseIn(Row):
    id: Key
    slug: str
    name: str = Field(max_length=80)
    category: str
    description: str = Field(max_length=600)
    difficulty: Literal["beginner", "intermediate", "advanced"]
    exercise_type: Literal["compound", "isolation"]
    equipment_ids: list[Key]
    equipment_match: Literal["all", "any"]
    unlisted_equipment: str | None = Field(max_length=120)
    starting_position: str = Field(max_length=600)
    movement_steps: list[str]
    breathing: str = Field(max_length=600)
    common_mistakes: list[str]
    safety: list[str]
    recommended_sets: str = Field(max_length=40)
    recommended_reps: str = Field(max_length=40)
    recommended_rest: str = Field(max_length=40)
    # No invented exercise media: real files arrive through the admin (phase 9), never through the seed.
    thumbnail: None = None
    media: None = None


class ExerciseMuscleIn(Row):
    exercise_id: Key
    muscle_id: Key
    role: Literal["primary", "secondary"]


class ScheduleDayIn(Row):
    day: Weekday
    routine_id: Key | None


class RoutineExerciseIn(Row):
    exercise_id: Key
    sets: int = Field(ge=1, le=20)
    reps: str = Field(max_length=40)
    rest_s: int = Field(ge=0, le=900)
    notes: str | None = Field(max_length=200)


class RoutineIn(Row):
    id: Key
    name: str = Field(max_length=80)
    focus: str = Field(max_length=60)
    estimated_minutes: int
    exercises: list[RoutineExerciseIn]


class ProgramIn(Row):
    id: Key
    name: str = Field(max_length=80)
    category_id: Key | None
    level: str | None
    weeks: int | None
    days_per_week: int | None
    access: Literal["free", "premium"]
    description: str | None = Field(max_length=600)
    schedule: list[ScheduleDayIn]
    routines: list[RoutineIn]


class Per100gIn(Row):
    kcal: Decimal = Field(ge=0)
    protein_g: Decimal = Field(ge=0)
    carbs_g: Decimal = Field(ge=0)
    fat_g: Decimal = Field(ge=0)


class PortionIn(Row):
    id: Key
    label: str = Field(max_length=80)
    grams: Decimal = Field(gt=0)
    approx: bool
    basis: str
    flag: str | None = None


class FoodIn(Row):
    id: Key
    display_name: str = Field(max_length=80)
    hindi_name: str | None = Field(max_length=80)
    diet_tags: list[Literal["veg", "vegan", "egg", "non_veg"]]
    category: str
    state: str
    per_100g: Per100gIn
    portions: list[PortionIn]
    estimate: bool
    source: str = Field(max_length=600)
    note: str | None = None
    flag: str | None = None


class MealItemIn(Row):
    food_id: Key
    portion_id: Key
    quantity: Decimal = Field(gt=0)


class MealPlanIn(Row):
    id: Key
    name: str = Field(max_length=80)
    diet_type: str
    modifiers: list[str]
    meals: dict[Meal, list[MealItemIn]]


class StructureIn(Row):
    structure_id: Key
    mesh_name: str = Field(max_length=120)
    category: str | None
    side: Literal["left", "right"] | None
    layer: str | None


class AnatomyModelIn(Row):
    model_id: Key
    display_name: str = Field(max_length=120)
    body: Literal["male", "female"]
    format: str
    format_note: str | None
    version: int = Field(ge=1)
    # The manifest says "published"; the database calls the live version "current".
    status: Literal["published"]
    placeholder: bool
    generated_at: datetime | None
    generator: str | None
    structures: list[StructureIn]


class PriceIn(Row):
    id: Key
    period: Literal["month", "year"]
    amount_inr: int | None


class PlanIn(Row):
    id: Key
    prices: list[PriceIn] = []


class FeaturedItemIn(Row):
    slot: Literal["home_program", "explore_exercise", "nutrition_food"]
    item_id: Key
    start: date
    end: date


class DemoUserIn(Row):
    name: str = Field(max_length=80)
    units: Literal["kg", "lb"]


class DemoSettingsIn(Row):
    theme: Literal["dark", "light", "system"]
    language: Literal["en", "hi"]


class DemoFile(Row):
    user: DemoUserIn
    settings: DemoSettingsIn
    active_program_id: Key | None
