"""The person's own foods and their food and water logs (API.md §10, §10a). Every amount is an estimate
(foods.json `estimate`)."""

import uuid
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field, StringConstraints

from app.core.instants import Instant, LoggedDay
from app.schemas.catalogue import Key, OwnName, Ref
from app.schemas.routines import CLIENT_ID_PATTERN
from app.schemas.workouts import NO_NUL

Meal = Literal["breakfast", "lunch", "snack", "dinner"]


class MealEdit(BaseModel):
    """PUT /v1/nutrition/meals/{client_id}: the entry, its id in the path."""

    eaten_on: LoggedDay
    meal: Meal
    food_id: Ref  # a catalogue key or `custom:<uuid>`
    portion_id: Key  # the portion's id within the food ("katori", "g"); an own food's `g` or `serving`
    # Units of the portion; grams for the `g` portion (foods.json portion_steps: up to 1000 g, 20 units).
    quantity: Annotated[float, Field(gt=0, le=1000)]
    logged_at: Instant | None = None


class MealUpload(MealEdit):
    """POST /v1/nutrition/meals."""

    client_id: Annotated[str, Field(pattern=CLIENT_ID_PATTERN)]


class LoggedMeal(BaseModel):
    """`Meal` in API.md §20. Amounts are worked out when saved, from the food as it was then (estimates)."""

    client_id: str
    eaten_on: date
    meal: Meal
    food_id: str
    portion_id: str
    quantity: float
    grams: float
    kcal: float
    protein_g: float
    carbs_g: float
    fat_g: float
    logged_at: datetime | None
    updated_at: datetime


class DayTotals(BaseModel):
    """Sums of the day's entries, unrounded (the apps round once for display, foods.json display_rounding)."""

    day: date
    kcal: float
    protein_g: float
    carbs_g: float
    fat_g: float


class MealList(BaseModel):
    items: list[LoggedMeal]
    day_totals: list[DayTotals]
    estimate: Literal[True] = True


class WaterUpdate(BaseModel):
    glass_ml: Annotated[int, Field(ge=50, le=1000)]
    glasses: Annotated[int, Field(ge=0, le=40)]


class WaterDay(BaseModel):
    day: date
    glass_ml: int
    glasses: int
    water_ml: int
    updated_at: datetime


class NutritionSummary(BaseModel):
    """Spec §16's daily summary (estimates)."""

    day: date
    kcal: float
    protein_g: float
    carbs_g: float
    fat_g: float
    water_ml: int
    estimate: Literal[True] = True


def cents(value: float) -> float:
    """Rounded to the columns' 2 places here, so the answer shows what is stored."""
    return round(value, 2)


Macro = Annotated[float, Field(ge=0, le=100), AfterValidator(cents)]


class OwnFoodValues(BaseModel):
    """Per 100 g, like a catalogue food's `per_100g`. A label that gives values per serving: the phone works
    out per 100 g (value x 100 / serving grams) before sending."""

    kcal: Annotated[float, Field(ge=0, le=900), AfterValidator(cents)]
    protein_g: Macro
    carbs_g: Macro
    fat_g: Macro


class Serving(BaseModel):
    label: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40, pattern=NO_NUL)
    ]
    grams: Annotated[float, Field(ge=0.01, le=2000), AfterValidator(cents)]  # 0.01 up: never rounded to 0


class OwnFoodUpload(BaseModel):
    """PUT /v1/me/foods/{client_uuid}: the whole food (create or replace)."""

    name: OwnName
    per_100g: OwnFoodValues
    serving: Serving | None = None  # the one portion besides grams ("1 bar", 45 g)


class OwnFood(OwnFoodUpload):
    """`OwnFood` in API.md §20."""

    id: str  # `custom:<client_uuid>`: what a food log entry's `food_id` calls it
    client_uuid: uuid.UUID
    own: Literal[True] = True  # the person's own values, not ours
    # Deleted, but the food log still names it: show it in the log, not when adding food.
    deleted: bool
    updated_at: datetime
