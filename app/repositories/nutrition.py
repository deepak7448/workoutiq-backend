"""The person's food and water logs. Every query is scoped to the owner."""

import uuid
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from fastapi_pagination.ext.sqlalchemy import apaginate
from sqlalchemy import Boolean, Row, Select, delete, func, literal_column, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import KeysetPage, KeysetParams
from app.models.nutrition import FoodPortion, NutritionFood, UserMeal, WaterLog

INSERTED = literal_column("xmax = 0", Boolean)


FoodPortionRow = Row[uuid.UUID, uuid.UUID, Decimal, Decimal, Decimal, Decimal, Decimal]
MealRow = Row[UserMeal, str, str]


async def food_portion(session: AsyncSession, food_key: str, portion_key: str) -> FoodPortionRow | None:
    """The food's per-100 g values and the portion's grams, archived foods included (an older log entry may
    name one)."""
    query = (
        select(
            NutritionFood.id.label("food_id"),
            FoodPortion.id.label("portion_id"),
            FoodPortion.grams,
            NutritionFood.kcal_100g,
            NutritionFood.protein_g_100g,
            NutritionFood.carbs_g_100g,
            NutritionFood.fat_g_100g,
        )
        .join(FoodPortion, FoodPortion.food_id == NutritionFood.id)
        .where(NutritionFood.key == food_key, FoodPortion.key == portion_key)
    )
    return (await session.execute(query)).first()


async def food_exists(session: AsyncSession, food_key: str) -> bool:
    return await session.scalar(select(NutritionFood.id).where(NutritionFood.key == food_key)) is not None


async def save_meal(
    session: AsyncSession, user_id: uuid.UUID, client_id: str, values: dict[str, Any], replace: bool
) -> bool:
    """Insert, or on an existing client_id replace it (`replace`) or leave it as it is. Returns True when
    the entry is new."""
    new = insert(UserMeal).values(user_id=user_id, client_id=client_id, **values)
    keys = ["user_id", "client_id"]
    if replace:
        query = new.on_conflict_do_update(index_elements=keys, set_={**values, "updated_at": func.now()})
    else:
        query = new.on_conflict_do_nothing(index_elements=keys)
    created = await session.scalar(query.returning(INSERTED))
    return bool(created)


def meals_query(user_id: uuid.UUID) -> Select[UserMeal, str, str]:
    return (
        select(UserMeal, NutritionFood.key.label("food_key"), FoodPortion.key.label("portion_key"))
        .join(NutritionFood, NutritionFood.id == UserMeal.food_id)
        .join(FoodPortion, FoodPortion.id == UserMeal.portion_id)
        .where(UserMeal.user_id == user_id)
    )


async def meal(session: AsyncSession, user_id: uuid.UUID, client_id: str) -> MealRow | None:
    query = (
        meals_query(user_id).where(UserMeal.client_id == client_id).execution_options(populate_existing=True)
    )
    return (await session.execute(query)).first()


async def meals(session: AsyncSession, user_id: uuid.UUID, first: date, last: date) -> Sequence[MealRow]:
    """By day, then in the order they were logged."""
    query = meals_query(user_id).where(UserMeal.eaten_on.between(first, last))
    query = query.order_by(
        UserMeal.eaten_on, UserMeal.logged_at.nulls_last(), UserMeal.created_at, UserMeal.id
    )
    return (await session.execute(query)).all()


async def meal_page(session: AsyncSession, user_id: uuid.UUID, params: KeysetParams) -> KeysetPage[MealRow]:
    """The whole log, newest day first, keyset-paged on (eaten_on, id)."""
    query = meals_query(user_id).order_by(UserMeal.eaten_on.desc(), UserMeal.id.desc())
    page: KeysetPage[MealRow] = await apaginate(session, query, params)
    return page


async def delete_meal(session: AsyncSession, user_id: uuid.UUID, client_id: str) -> None:
    await session.execute(
        delete(UserMeal).where(UserMeal.user_id == user_id, UserMeal.client_id == client_id)
    )


async def day_sums(
    session: AsyncSession, user_id: uuid.UUID, day: date
) -> Row[Decimal, Decimal, Decimal, Decimal]:
    query = select(
        func.coalesce(func.sum(UserMeal.kcal), 0).label("kcal"),
        func.coalesce(func.sum(UserMeal.protein_g), 0).label("protein_g"),
        func.coalesce(func.sum(UserMeal.carbs_g), 0).label("carbs_g"),
        func.coalesce(func.sum(UserMeal.fat_g), 0).label("fat_g"),
    ).where(UserMeal.user_id == user_id, UserMeal.eaten_on == day)
    return (await session.execute(query)).one()


# --- water ---


async def save_water(
    session: AsyncSession, user_id: uuid.UUID, day: date, glass_ml: int, glasses: int
) -> WaterLog:
    values = {"glass_ml": glass_ml, "glasses": glasses}
    new = insert(WaterLog).values(user_id=user_id, day=day, **values)
    query = new.on_conflict_do_update(
        index_elements=["user_id", "day"], set_={**values, "updated_at": func.now()}
    ).returning(WaterLog)
    return (await session.scalars(query, execution_options={"populate_existing": True})).one()


async def water(session: AsyncSession, user_id: uuid.UUID, first: date, last: date) -> Sequence[WaterLog]:
    query = (
        select(WaterLog)
        .where(WaterLog.user_id == user_id, WaterLog.day.between(first, last))
        .order_by(WaterLog.day)
    )
    return (await session.scalars(query)).all()


async def water_page(session: AsyncSession, user_id: uuid.UUID, params: KeysetParams) -> KeysetPage[WaterLog]:
    """The whole log, newest day first, keyset-paged on (day, id)."""
    query = select(WaterLog).where(WaterLog.user_id == user_id)
    page: KeysetPage[WaterLog] = await apaginate(
        session, query.order_by(WaterLog.day.desc(), WaterLog.id.desc()), params
    )
    return page
