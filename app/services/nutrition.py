"""The person's own foods and their food and water logs (API.md §10, §10a), the same math as the phone's
`nutrition_math.dart`:
grams = portion grams x quantity; each value = per 100 g x grams / 100. Stored to 0.01 when saved, from the
food as it was then; totals are sums of the stored values, rounded by the apps for display. Estimates."""

import uuid
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import field_error
from app.core.messages import FieldError
from app.core.own_refs import own_ref, own_uuid
from app.core.pagination import KeysetPage, KeysetParams
from app.models.nutrition import UserFood, WaterLog
from app.repositories import nutrition as repo
from app.schemas.nutrition import (
    DayTotals,
    LoggedMeal,
    MealEdit,
    MealList,
    NutritionSummary,
    OwnFood,
    OwnFoodUpload,
    OwnFoodValues,
    Serving,
    WaterDay,
)
from app.services import rate_limit
from app.services.meta import MetaService

CENT = Decimal("0.01")
# A security bound (code, not configuration): no one entry is over 10 kg of food.
MAX_ENTRY_GRAMS = Decimal(10_000)
# The longest range one read returns (a month of meals, a year of water).
MAX_MEAL_DAYS = 31
MAX_WATER_DAYS = 366
NUTRIENTS = (
    ("kcal", "kcal_100g"),
    ("protein_g", "protein_g_100g"),
    ("carbs_g", "carbs_g_100g"),
    ("fat_g", "fat_g_100g"),
)


def days_asked(on: date | None, first: date | None, last: date | None, most_days: int) -> tuple[date, date]:
    """`?date=` (one day) or `?from=&to=` (both inclusive, at most `most_days` days)."""
    if on is not None:
        return on, on
    if first is None or last is None:
        raise field_error("date", FieldError.FIELD_REQUIRED)
    if last < first:
        raise field_error("to", FieldError.FIELD_INVALID)
    if (last - first).days >= most_days:
        raise field_error("to", FieldError.TOO_LARGE, max=most_days)
    return first, last


def meal_of(row: Any) -> LoggedMeal:
    entry = row.UserMeal
    return LoggedMeal(
        client_id=entry.client_id,
        eaten_on=entry.eaten_on,
        meal=entry.meal,
        food_id=row.food_key,
        portion_id=row.portion_key,
        quantity=float(entry.quantity),
        grams=float(entry.grams),
        kcal=float(entry.kcal),
        protein_g=float(entry.protein_g),
        carbs_g=float(entry.carbs_g),
        fat_g=float(entry.fat_g),
        logged_at=entry.logged_at,
        updated_at=entry.updated_at,
    )


def own_food_of(row: UserFood) -> OwnFood:
    serving = None
    if row.serving_label is not None and row.serving_grams is not None:
        serving = Serving(label=row.serving_label, grams=float(row.serving_grams))
    return OwnFood(
        id=own_ref(row.client_uuid),
        client_uuid=row.client_uuid,
        name=row.name,
        per_100g=OwnFoodValues(
            kcal=float(row.kcal_100g),
            protein_g=float(row.protein_g_100g),
            carbs_g=float(row.carbs_g_100g),
            fat_g=float(row.fat_g_100g),
        ),
        serving=serving,
        deleted=row.deleted_at is not None,
        updated_at=row.updated_at,
    )


def water_day(row: WaterLog) -> WaterDay:
    return WaterDay(
        day=row.day,
        glass_ml=row.glass_ml,
        glasses=row.glasses,
        water_ml=row.glass_ml * row.glasses,
        updated_at=row.updated_at,
    )


class NutritionService:
    def __init__(self, session: AsyncSession, redis: Redis, meta: MetaService) -> None:
        self.session = session
        self.redis = redis
        self.meta = meta

    async def entry_values(self, user_id: uuid.UUID, entry: MealEdit) -> dict[str, Any]:
        """The row to store: what it names, grams and the amounts, from the food as it is now."""
        if client_uuid := own_uuid(entry.food_id):
            food, portion_grams, names = await self.own_food_portion(user_id, client_uuid, entry.portion_id)
        else:
            food, portion_grams, names = await self.catalogue_food_portion(entry.food_id, entry.portion_id)
        quantity = Decimal(str(entry.quantity)).quantize(CENT, ROUND_HALF_UP)
        grams = portion_grams * quantity
        if grams > MAX_ENTRY_GRAMS:
            most = (MAX_ENTRY_GRAMS / portion_grams).quantize(CENT, rounding="ROUND_DOWN")
            raise field_error("quantity", FieldError.TOO_LARGE, max=float(most))
        values = {
            "eaten_on": entry.eaten_on,
            "meal": entry.meal,
            **names,
            "quantity": quantity,
            "grams": grams.quantize(CENT, ROUND_HALF_UP),
            "logged_at": entry.logged_at,
        }
        for name, per_100g in NUTRIENTS:
            values[name] = (getattr(food, per_100g) * grams / 100).quantize(CENT, ROUND_HALF_UP)
        return values

    async def catalogue_food_portion(
        self, food_key: str, portion_key: str
    ) -> tuple[Any, Decimal, dict[str, Any]]:
        """(the per-100 g values, the portion's grams, the entry's columns naming them)."""
        food = await repo.food_portion(self.session, food_key, portion_key)
        if food is None:
            known_food = await repo.food_exists(self.session, food_key)
            raise field_error("portion_id" if known_food else "food_id", FieldError.FIELD_INVALID)
        names = {
            "food_id": food.food_id,
            "portion_id": food.portion_id,
            "user_food_id": None,
            "own_portion": None,
        }
        return food, food.grams, names

    async def own_food_portion(
        self, user_id: uuid.UUID, client_uuid: uuid.UUID, portion: str
    ) -> tuple[Any, Decimal, dict[str, Any]]:
        """The same for one of the person's own foods: portion `g`, or `serving` when it has one."""
        food = await repo.own_food_for_entry(self.session, user_id, client_uuid)
        if food is None:
            raise field_error("food_id", FieldError.FIELD_INVALID)
        if portion == "g":
            portion_grams = Decimal(1)
        elif portion == "serving" and food.serving_grams is not None:
            portion_grams = food.serving_grams
        else:
            raise field_error("portion_id", FieldError.FIELD_INVALID)
        names = {"food_id": None, "portion_id": None, "user_food_id": food.id, "own_portion": portion}
        return food, portion_grams, names

    async def save_meal(
        self, user_id: uuid.UUID, client_id: str, entry: MealEdit, replace: bool
    ) -> tuple[LoggedMeal, bool]:
        """POST (`replace` False: an existing client_id is answered as stored, so a create retried after an
        edit can't undo it) and PUT (create or replace). Returns (meal, created)."""
        values = await self.entry_values(user_id, entry)
        created = await repo.save_meal(self.session, user_id, client_id, values, replace)
        if created:  # checked before commit: over the cap, nothing is stored
            new_meals = (await self.meta.limits()).daily.new_meals
            await rate_limit.enforce(self.redis, f"food_day:{user_id}", new_meals, rate_limit.DAY_S)
        row = await repo.meal(self.session, user_id, client_id)
        await self.session.commit()
        return meal_of(row), created

    async def meals(
        self, user_id: uuid.UUID, on: date | None, start: date | None, end: date | None
    ) -> MealList:
        first, last = days_asked(on, start, end, MAX_MEAL_DAYS)
        items = [meal_of(row) for row in await repo.meals(self.session, user_id, first, last)]
        totals: dict[date, DayTotals] = {}
        for item in items:
            empty = DayTotals(day=item.eaten_on, kcal=0, protein_g=0, carbs_g=0, fat_g=0)
            day = totals.setdefault(item.eaten_on, empty)
            day.kcal += item.kcal
            day.protein_g += item.protein_g
            day.carbs_g += item.carbs_g
            day.fat_g += item.fat_g
        for day in totals.values():
            # Sums of 0.01 amounts, so 2 places are exact (float addition adds noise past them).
            day.kcal, day.protein_g = round(day.kcal, 2), round(day.protein_g, 2)
            day.carbs_g, day.fat_g = round(day.carbs_g, 2), round(day.fat_g, 2)
        return MealList(items=items, day_totals=list(totals.values()))

    async def meal_page(self, user_id: uuid.UUID, params: KeysetParams) -> KeysetPage[LoggedMeal]:
        rows = await repo.meal_page(self.session, user_id, params)
        return KeysetPage(items=[meal_of(row) for row in rows.items], next_cursor=rows.next_cursor)

    async def meal(self, user_id: uuid.UUID, client_id: str) -> LoggedMeal | None:
        row = await repo.meal(self.session, user_id, client_id)
        return meal_of(row) if row else None

    async def delete_meal(self, user_id: uuid.UUID, client_id: str) -> None:
        await repo.delete_meal(self.session, user_id, client_id)
        await self.session.commit()

    # --- own foods ---

    async def own_foods(self, user_id: uuid.UUID) -> list[OwnFood]:
        return [own_food_of(row) for row in await repo.own_foods(self.session, user_id)]

    async def save_own_food(
        self, user_id: uuid.UUID, client_uuid: uuid.UUID, upload: OwnFoodUpload
    ) -> tuple[OwnFood, bool]:
        """Create or replace. Returns (food, created). A new one (or a deleted one sent again) may be refused
        past `own_items.max_foods`; replacing a kept one always works. Log entries keep the amounts they were
        saved with."""
        await repo.lock_own_foods(self.session, user_id)
        if not await repo.own_food_is_live(self.session, user_id, client_uuid):
            most = (await self.meta.own_items()).max_foods
            if await repo.live_own_foods(self.session, user_id) >= most:
                raise field_error("foods", FieldError.TOO_LARGE, max=most)
        serving = upload.serving
        values = {
            "name": upload.name,
            "kcal_100g": upload.per_100g.kcal,
            "protein_g_100g": upload.per_100g.protein_g,
            "carbs_g_100g": upload.per_100g.carbs_g,
            "fat_g_100g": upload.per_100g.fat_g,
            "serving_label": serving.label if serving else None,
            "serving_grams": serving.grams if serving else None,
        }
        row, created = await repo.save_own_food(self.session, user_id, client_uuid, values)
        food = own_food_of(row)
        await self.session.commit()
        return food, created

    async def delete_own_food(self, user_id: uuid.UUID, client_uuid: uuid.UUID) -> None:
        """Also when it is already gone. One the food log still names is only marked deleted."""
        await repo.delete_own_food(self.session, user_id, client_uuid)
        await self.session.commit()

    # --- water ---

    async def save_water(self, user_id: uuid.UUID, day: date, glass_ml: int, glasses: int) -> WaterDay:
        row = await repo.save_water(self.session, user_id, day, glass_ml, glasses)
        await self.session.commit()
        return water_day(row)

    async def water(self, user_id: uuid.UUID, start: date | None, end: date | None) -> list[WaterDay]:
        first, last = days_asked(None, start, end, MAX_WATER_DAYS)
        return [water_day(row) for row in await repo.water(self.session, user_id, first, last)]

    async def water_page(self, user_id: uuid.UUID, params: KeysetParams) -> KeysetPage[WaterDay]:
        rows = await repo.water_page(self.session, user_id, params)
        return KeysetPage(items=[water_day(row) for row in rows.items], next_cursor=rows.next_cursor)

    async def summary(self, user_id: uuid.UUID, day: date) -> NutritionSummary:
        sums = await repo.day_sums(self.session, user_id, day)
        water = await repo.water(self.session, user_id, day, day)
        return NutritionSummary(
            day=day,
            kcal=float(sums.kcal),
            protein_g=float(sums.protein_g),
            carbs_g=float(sums.carbs_g),
            fat_g=float(sums.fat_g),
            water_ml=sum(row.glass_ml * row.glasses for row in water),
        )
