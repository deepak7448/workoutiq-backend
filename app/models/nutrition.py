"""Foods, portions, sample meal plans, people's own foods, and their food and water logs (DATA_MODEL §8).
Every value is an estimate."""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, ForeignKey, Index, Numeric, SmallInteger, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, CatalogueKey, Timestamps, UuidPk, key_check, max_length, one_of
from app.models.auth import owner_fk
from app.models.catalogue import trigram_index

MEALS = ("breakfast", "lunch", "snack", "dinner")
# An own food's portions: grams, and its serving when it has one.
OWN_PORTIONS = ("g", "serving")


class NutritionFood(UuidPk, Timestamps, CatalogueKey, Base):
    __tablename__ = "nutrition_foods"
    __table_args__ = (
        key_check(),
        max_length("display_name", 80),
        max_length("source", 600),
        CheckConstraint("diet_tags <@ ARRAY['veg', 'vegan', 'egg', 'non_veg']", name="diet_tags"),
        CheckConstraint(
            "kcal_100g >= 0 AND protein_g_100g >= 0 AND carbs_g_100g >= 0 AND fat_g_100g >= 0",
            name="per_100g_not_negative",
        ),
        trigram_index("ix_nutrition_foods_display_name_trgm", "display_name"),
    )

    display_name: Mapped[str] = mapped_column(Text)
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
    # The staff member who last edited it (NULL once that account is purged).
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # Set by every admin edit; NULL = an untouched seed row, which the seed may update (DATA_MODEL §17).
    admin_edited_at: Mapped[datetime | None]

    portions: Mapped[list["FoodPortion"]] = relationship(order_by=lambda: FoodPortion.position, lazy="raise")


class FoodPortion(UuidPk, Timestamps, Base):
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


class MealPlan(UuidPk, Timestamps, CatalogueKey, Base):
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


class UserFood(UuidPk, Timestamps, Base):
    """One of the person's own foods (API.md §10a): their values, not ours. Deleting one that the food log
    still uses only marks it `deleted_at`, so the log keeps its name; the nightly purge removes it once
    nothing uses it."""

    __tablename__ = "user_foods"
    __table_args__ = (
        UniqueConstraint("user_id", "client_uuid"),
        # The nightly purge's sweep of deleted ones.
        Index("ix_user_foods_deleted_at", "deleted_at", postgresql_where=text("deleted_at IS NOT NULL")),
        max_length("name", 80),
        max_length("serving_label", 40),
        CheckConstraint("kcal_100g BETWEEN 0 AND 900", name="kcal_100g"),
        CheckConstraint(
            "protein_g_100g BETWEEN 0 AND 100 AND carbs_g_100g BETWEEN 0 AND 100"
            " AND fat_g_100g BETWEEN 0 AND 100",
            name="macros_100g",
        ),
        CheckConstraint("serving_grams > 0 AND serving_grams <= 2000", name="serving_grams"),
        CheckConstraint("(serving_label IS NULL) = (serving_grams IS NULL)", name="serving_complete"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk())
    client_uuid: Mapped[uuid.UUID]
    name: Mapped[str] = mapped_column(Text)
    kcal_100g: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    protein_g_100g: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    carbs_g_100g: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    fat_g_100g: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    # The one portion besides grams (the pack's "1 bar", 45 g); both or neither.
    serving_label: Mapped[str | None] = mapped_column(Text)
    serving_grams: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    deleted_at: Mapped[datetime | None]


class UserMeal(UuidPk, Timestamps, Base):
    """One food log entry. The amounts are worked out when it is saved, from the food as it was then, so an
    admin edit of the food never rewrites someone's history."""

    __tablename__ = "user_meals"
    __table_args__ = (
        UniqueConstraint("user_id", "client_id"),
        Index("ix_user_meals_user_id_eaten_on", "user_id", "eaten_on"),
        one_of("meal", *MEALS),
        max_length("client_id", 64),
        CheckConstraint("quantity > 0 AND quantity <= 1000", name="quantity"),
        CheckConstraint("grams > 0 AND grams <= 10000", name="grams"),
        CheckConstraint("kcal >= 0 AND protein_g >= 0 AND carbs_g >= 0 AND fat_g >= 0", name="not_negative"),
        CheckConstraint(
            "(food_id IS NOT NULL AND portion_id IS NOT NULL AND user_food_id IS NULL"
            " AND own_portion IS NULL)"
            " OR (food_id IS NULL AND portion_id IS NULL AND user_food_id IS NOT NULL"
            " AND own_portion IS NOT NULL)",
            name="one_food",
        ),
        one_of("own_portion", *OWN_PORTIONS),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk())
    client_id: Mapped[str] = mapped_column(Text)  # the phone's entry id
    eaten_on: Mapped[date]  # the person's local day
    meal: Mapped[str] = mapped_column(Text)
    # RESTRICT (indexed for its check): a food or portion in someone's log can't be deleted.
    food_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("nutrition_foods.id", ondelete="RESTRICT"), index=True
    )
    portion_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("food_portions.id", ondelete="RESTRICT"), index=True
    )
    # Or one of the person's own foods, with its portion. NO ACTION, not RESTRICT: checked at the end of the
    # statement, so deleting the account (which cascades to both) works.
    # Checked at commit, like own_exercise_fk: an account deletion cascades to both sides.
    user_food_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("user_foods.id", deferrable=True, initially="DEFERRED"), index=True
    )
    own_portion: Mapped[str | None] = mapped_column(Text)
    quantity: Mapped[Decimal] = mapped_column(Numeric(6, 2))
    grams: Mapped[Decimal] = mapped_column(Numeric(8, 2))
    kcal: Mapped[Decimal] = mapped_column(Numeric(8, 2))
    protein_g: Mapped[Decimal] = mapped_column(Numeric(8, 2))
    carbs_g: Mapped[Decimal] = mapped_column(Numeric(8, 2))
    fat_g: Mapped[Decimal] = mapped_column(Numeric(8, 2))
    logged_at: Mapped[datetime | None]


class WaterLog(UuidPk, Timestamps, Base):
    __tablename__ = "water_logs"
    __table_args__ = (
        UniqueConstraint("user_id", "day"),
        CheckConstraint("glass_ml BETWEEN 50 AND 1000", name="glass_ml"),
        CheckConstraint("glasses BETWEEN 0 AND 40", name="glasses"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk())
    day: Mapped[date]
    glass_ml: Mapped[int] = mapped_column(SmallInteger)
    glasses: Mapped[int] = mapped_column(SmallInteger)
