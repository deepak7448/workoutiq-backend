"""Foods, portions and sample meal plans (DATA_MODEL §8). Every value is an estimate."""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, ForeignKey, Numeric, SmallInteger, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, CatalogueKey, Timestamps, Translated, UuidPk, key_check, max_length, one_of
from app.models.catalogue import trigram_index

MEALS = ("breakfast", "lunch", "snack", "dinner")


class NutritionFood(UuidPk, Timestamps, CatalogueKey, Translated, Base):
    __tablename__ = "nutrition_foods"
    __table_args__ = (
        key_check(),
        max_length("display_name", 80),
        max_length("hindi_name", 80),
        max_length("source", 600),
        CheckConstraint("diet_tags <@ ARRAY['veg', 'vegan', 'egg', 'non_veg']", name="diet_tags"),
        CheckConstraint(
            "kcal_100g >= 0 AND protein_g_100g >= 0 AND carbs_g_100g >= 0 AND fat_g_100g >= 0",
            name="per_100g_not_negative",
        ),
        trigram_index("ix_nutrition_foods_display_name_trgm", "display_name"),
        trigram_index("ix_nutrition_foods_hindi_name_trgm", "hindi_name"),
    )

    display_name: Mapped[str] = mapped_column(Text)
    # A search alias in Latin letters ("paneer"), not a translation.
    hindi_name: Mapped[str | None] = mapped_column(Text)
    diet_tags: Mapped[list[str]] = mapped_column(ARRAY(Text))
    category: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text)
    kcal_100g: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    protein_g_100g: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    carbs_g_100g: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    fat_g_100g: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    estimate: Mapped[bool] = mapped_column(server_default="true")
    source: Mapped[str] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)
    flag: Mapped[str | None] = mapped_column(Text)
    archived_at: Mapped[datetime | None]

    portions: Mapped[list["FoodPortion"]] = relationship(order_by=lambda: FoodPortion.position, lazy="raise")


class FoodPortion(UuidPk, Timestamps, Translated, Base):
    __tablename__ = "food_portions"
    __table_args__ = (
        UniqueConstraint("food_id", "key"),
        max_length("label", 80),
        CheckConstraint("grams > 0", name="grams_positive"),
    )

    food_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("nutrition_foods.id", ondelete="CASCADE"))
    key: Mapped[str] = mapped_column(Text)
    label: Mapped[str] = mapped_column(Text)
    grams: Mapped[Decimal] = mapped_column(Numeric(7, 2))
    approx: Mapped[bool]
    basis: Mapped[str] = mapped_column(Text)
    flag: Mapped[str | None] = mapped_column(Text)
    position: Mapped[int] = mapped_column(SmallInteger)


class MealPlan(UuidPk, Timestamps, CatalogueKey, Translated, Base):
    """Sample days, not prescriptions."""

    __tablename__ = "meal_plans"
    __table_args__ = (key_check(), max_length("name", 80))

    name: Mapped[str] = mapped_column(Text)
    diet_type: Mapped[str] = mapped_column(Text)
    modifiers: Mapped[list[str]] = mapped_column(ARRAY(Text))
    sample: Mapped[bool] = mapped_column(server_default="true")

    items: Mapped[list["MealPlanItem"]] = relationship(
        order_by=lambda: (MealPlanItem.meal, MealPlanItem.position), lazy="raise"
    )


class MealPlanItem(UuidPk, Timestamps, Base):
    __tablename__ = "meal_plan_items"
    __table_args__ = (UniqueConstraint("meal_plan_id", "meal", "position"), one_of("meal", *MEALS))

    meal_plan_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("meal_plans.id", ondelete="CASCADE"))
    meal: Mapped[str] = mapped_column(Text)
    food_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("nutrition_foods.id", ondelete="RESTRICT"))
    portion_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("food_portions.id", ondelete="RESTRICT"))
    quantity: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    position: Mapped[int] = mapped_column(SmallInteger)

    food: Mapped[NutritionFood] = relationship(lazy="joined")
    portion: Mapped[FoodPortion] = relationship(lazy="joined")
