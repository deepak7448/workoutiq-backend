"""The person's food and water logs (API.md §10). Every amount is an estimate (foods.json `estimate`)."""

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from app.core.instants import Instant, LoggedDay
from app.schemas.catalogue import Key
from app.schemas.routines import CLIENT_ID_PATTERN

Meal = Literal["breakfast", "lunch", "snack", "dinner"]


class MealEdit(BaseModel):
    """PUT /v1/nutrition/meals/{client_id}: the entry, its id in the path."""

    eaten_on: LoggedDay
    meal: Meal
    food_id: Key
    portion_id: Key  # the portion's id within the food ("katori", "g")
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
