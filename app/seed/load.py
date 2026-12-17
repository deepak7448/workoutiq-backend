"""Writes the checked seed data in one transaction (DATA_MODEL §17).

Each table is upserted by its key, and only rows whose values differ are touched, so a second run reports
"0 inserted, 0 updated". Catalogue rows missing from the files are reported, never deleted; the child rows of
a seeded parent (an exercise's muscles, a program's routines, a food's portions, …) follow the files exactly.
"""

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import (
    Boolean,
    ColumnElement,
    Integer,
    Table,
    and_,
    cast,
    delete,
    func,
    literal_column,
    or_,
    select,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from app.models.auth import Profile, User, UserSettings
from app.models.billing import SubscriptionProduct
from app.models.catalogue import (
    AnatomicalMuscle,
    Equipment,
    Exercise,
    ExerciseMedia,
    ExerciseMuscle,
    FeaturedItem,
    MuscleGroup,
    WorkoutCategory,
    exercise_equipment,
    muscle_related,
)
from app.models.configuration import ConfigKey, Configuration
from app.models.nutrition import FoodPortion, MealPlan, MealPlanItem, NutritionFood
from app.models.programs import WorkoutPlan, WorkoutPlanExercise, WorkoutPlanRoutine, WorkoutPlanSchedule
from app.seed.read import SeedData
from app.seed.report import Report, SeedError

# The dev seed never uses the address in demo.json, which may be a real domain (DECISIONS "Demo email").
DEMO_EMAIL = "demo@example.com"
MEDIA_KINDS = ("image", "video")

Row = dict[str, Any]


def table_of(model: Any) -> Table:
    # Only for typing: SQLAlchemy types `Model.__table__` as a FromClause, which `insert()` and `.c[...]`
    # don't accept.
    table: Table = model.__table__
    return table


def hindi(overlay: dict[str, Any] | None, *fields: str) -> dict[str, Any]:
    """The `i18n` column: `{"hi": {field: text}}` for the fields the overlay has; missing ones fall back to
    English when read."""
    texts = {field: overlay[field] for field in fields if overlay and overlay.get(field) is not None}
    return {"hi": texts} if texts else {}


class Loader:
    def __init__(self, conn: AsyncConnection, data: SeedData) -> None:
        self.conn = conn
        self.data = data
        self.report = Report()

    async def run(self) -> Report:
        groups = await self.load_muscle_groups()
        muscles = await self.load_muscles(groups)
        equipment = await self.load_simple_table(Equipment, self.equipment_rows())
        categories = await self.load_simple_table(WorkoutCategory, self.category_rows())
        exercises = await self.load_exercises(muscles, equipment)
        await self.load_programs(categories, exercises)
        await self.load_foods()
        await self.load_subscription_products()
        await self.load_featured_items()
        await self.report_rows_not_in_files()
        if self.report.changed:
            self.report.catalog_version = await self.bump_catalog_version()
        return self.report

    # --- generic writes ---

    async def upsert(
        self,
        table: Table,
        rows: Sequence[Row],
        conflict: list[str],
        *,
        only_if: ColumnElement[bool] | None = None,
        conflict_where: ColumnElement[bool] | None = None,
    ) -> None:
        """INSERT … ON CONFLICT DO UPDATE, touching a row only when a value differs. `only_if` protects rows
        (admin edits)."""
        if not rows:
            return
        statement = insert(table).values(list(rows))
        columns = [name for name in rows[0] if name not in conflict]
        if not columns:
            statement = statement.on_conflict_do_nothing(index_elements=conflict, index_where=conflict_where)
        else:
            changed = or_(*(table.c[name].is_distinct_from(statement.excluded[name]) for name in columns))
            values: dict[str, Any] = {name: statement.excluded[name] for name in columns}
            if "updated_at" in table.c:
                values["updated_at"] = func.now()
            statement = statement.on_conflict_do_update(
                index_elements=conflict,
                index_where=conflict_where,
                set_=values,
                where=changed if only_if is None else and_(changed, only_if),
            )
        # xmax = 0 only on a freshly inserted row; unchanged rows return nothing.
        result = await self.conn.execute(statement.returning(literal_column("xmax = 0", Boolean)))
        inserted = list(result.scalars())
        self.report.count(table.name, inserted=sum(inserted), updated=len(inserted) - sum(inserted))

    async def remove_others(
        self, table: Table, scope: ColumnElement[bool], key: list[str], keep: list[tuple[Any, ...]]
    ) -> None:
        """Deletes the rows in `scope` whose `key` isn't in `keep` (a seeded parent's children follow the
        files)."""
        columns = tuple_(*(table.c[name] for name in key))
        result = await self.conn.execute(delete(table).where(scope, columns.not_in(keep)))
        self.report.count(table.name, removed=result.rowcount)

    async def ids(self, model: Any) -> dict[str, uuid.UUID]:
        rows = await self.conn.execute(select(model.key, model.id).where(model.key.is_not(None)))
        return {key: row_id for key, row_id in rows}

    async def load_simple_table(self, model: Any, rows: list[Row]) -> dict[str, uuid.UUID]:
        await self.upsert(table_of(model), rows, ["key"])
        return await self.ids(model)

    async def load_admin_table(self, model: Any, rows: list[Row]) -> tuple[dict[str, uuid.UUID], set[str]]:
        """Like load_simple_table, but a row an admin edited or deleted (`admin_edited_at` set) keeps its
        values and is reported. Returns every key's id and the seeded keys still following the files (their
        child rows follow too; an edited row keeps its own)."""
        table = table_of(model)
        edited_only = table.c.admin_edited_at.is_(None)
        await self.upsert(table, rows, ["key"], only_if=edited_only)
        keys = [row["key"] for row in rows]
        query = select(model.key).where(model.key.in_(keys), model.admin_edited_at.is_not(None))
        edited = set(await self.conn.scalars(query))
        self.report.kept_admin_edits += sorted(f"{table.name}/{key}" for key in edited)
        return await self.ids(model), set(keys) - edited

    # --- muscles, equipment, categories ---

    async def load_muscle_groups(self) -> dict[str, uuid.UUID]:
        overlay = self.data.hindi["muscle_groups"]
        rows = [
            {
                "key": group.id,
                "display_name": group.display_name,
                "group_word": group.group_word,
                "sort_order": group.order,
                "icon": group.icon,
                "icon_label": group.icon_label,
                "i18n": hindi(overlay.get(group.id), "display_name", "group_word", "icon_label"),
            }
            for group in self.data.groups
        ]
        groups, _ = await self.load_admin_table(MuscleGroup, rows)
        return groups

    async def load_muscles(self, groups: dict[str, uuid.UUID]) -> dict[str, uuid.UUID]:
        overlay = self.data.hindi["muscles"]
        texts = ("display_name", "common_name", "location", "primary_function", "secondary_function")
        rows = [
            {
                "key": muscle.id,
                **{field: getattr(muscle, field) for field in texts},
                "group_id": groups[muscle.group],
                "layer": muscle.layer,
                "views": muscle.views,
                "position": position,
                "i18n": hindi(overlay.get(muscle.id), *texts),
            }
            for position, muscle in enumerate(self.data.muscles)
        ]
        muscles, open_keys = await self.load_admin_table(AnatomicalMuscle, rows)
        related_rows = [
            {"muscle_id": muscles[m.id], "related_muscle_id": muscles[related], "position": position}
            for m in self.data.muscles
            if m.id in open_keys
            for position, related in enumerate(m.related)
        ]
        pairs = [(row["muscle_id"], row["related_muscle_id"]) for row in related_rows]
        await self.upsert(muscle_related, related_rows, ["muscle_id", "related_muscle_id"])
        seeded = [muscles[key] for key in open_keys]
        await self.remove_others(
            muscle_related, muscle_related.c.muscle_id.in_(seeded), ["muscle_id", "related_muscle_id"], pairs
        )
        return muscles

    def equipment_rows(self) -> list[Row]:
        overlay = self.data.hindi["equipment"]
        return [
            {
                "key": row.id,
                "display_name": row.display_name,
                "position": position,
                "i18n": hindi(overlay.get(row.id), "display_name"),
            }
            for position, row in enumerate(self.data.equipment)
        ]

    def category_rows(self) -> list[Row]:
        overlay = self.data.hindi["workout_categories"]
        return [
            {
                "key": row.id,
                "name": row.name,
                "description": row.description,
                "level": row.level,
                "days_per_week": row.days_per_week,
                "equipment_note": row.equipment_note,
                "position": position,
                "i18n": hindi(overlay.get(row.id), "name", "description", "equipment_note"),
            }
            for position, row in enumerate(self.data.categories)
        ]

    # --- exercises ---

    async def load_exercises(
        self, muscles: dict[str, uuid.UUID], equipment: dict[str, uuid.UUID]
    ) -> dict[str, uuid.UUID]:
        overlay = self.data.hindi["exercises"]
        texts = (
            "name",
            "description",
            "starting_position",
            "movement_steps",
            "breathing",
            "common_mistakes",
            "safety",
            "recommended_reps",
            "recommended_rest",
            "unlisted_equipment",
        )
        plain = ("slug", "category", "difficulty", "exercise_type", "equipment_match", "recommended_sets")
        rows = [
            {
                "key": exercise.id,
                **{field: getattr(exercise, field) for field in (*texts, *plain)},
                # A seeded exercise nobody edited in the admin is live; archiving is an admin edit.
                "status": "published",
                "archived_at": None,
                "position": position,
                "i18n": hindi(overlay.get(exercise.id), *texts),
            }
            for position, exercise in enumerate(self.data.exercises)
        ]
        exercises, open_keys = await self.load_admin_table(Exercise, rows)
        seeded_keys = [exercise.id for exercise in self.data.exercises]
        open_ids = [exercises[key] for key in open_keys]

        gear_rows = [
            {"exercise_id": exercises[e.id], "equipment_id": equipment[item], "position": position}
            for e in self.data.exercises
            if e.id in open_keys
            for position, item in enumerate(e.equipment_ids)
        ]
        gear = [(row["exercise_id"], row["equipment_id"]) for row in gear_rows]
        await self.upsert(exercise_equipment, gear_rows, ["exercise_id", "equipment_id"])
        await self.remove_others(
            exercise_equipment,
            exercise_equipment.c.exercise_id.in_(open_ids),
            ["exercise_id", "equipment_id"],
            gear,
        )

        # The index in the whole file: the snapshot lists the mapping in the file's order (DECISIONS D-22).
        mappings = [
            {
                "exercise_id": exercises[m.exercise_id],
                "muscle_id": muscles[m.muscle_id],
                "role": m.role,
                "position": position,
            }
            for position, m in enumerate(self.data.exercise_muscles)
            if m.exercise_id in open_keys
        ]
        mapping_table = table_of(ExerciseMuscle)
        await self.upsert(mapping_table, mappings, ["exercise_id", "muscle_id"])
        await self.remove_others(
            mapping_table,
            mapping_table.c.exercise_id.in_(open_ids),
            ["exercise_id", "muscle_id"],
            [(m["exercise_id"], m["muscle_id"]) for m in mappings],
        )

        # Two empty slots per exercise: "Demo video, pending" until a real file is uploaded (phase 9).
        slots = [{"exercise_id": exercises[key], "kind": kind} for key in seeded_keys for kind in MEDIA_KINDS]
        await self.upsert(table_of(ExerciseMedia), slots, ["exercise_id", "kind"])
        return exercises

    # --- programs ---

    async def load_programs(self, categories: dict[str, uuid.UUID], exercises: dict[str, uuid.UUID]) -> None:
        overlay = self.data.hindi["programs"]
        plan_rows = [
            {
                "kind": "program",
                "key": program.id,
                "name": program.name,
                "category_id": categories[program.category_id] if program.category_id else None,
                "level": program.level,
                "weeks": program.weeks,
                "days_per_week": program.days_per_week,
                "access": program.access,
                "description": program.description,
                "status": "published",
                "i18n": hindi(overlay.get(program.id), "description"),
            }
            for program in self.data.programs
        ]
        plans, open_keys = await self.load_admin_table(WorkoutPlan, plan_rows)
        programs = [program for program in self.data.programs if program.id in open_keys]
        plan_ids = [plans[program.id] for program in programs]

        routine_rows: list[Row] = []
        for program in programs:
            routine_overlays = {r["id"]: r for r in overlay.get(program.id, {}).get("routines", [])}
            routine_rows += [
                {
                    "plan_id": plans[program.id],
                    "key": routine.id,
                    "name": routine.name,
                    "focus": routine.focus,
                    "estimated_minutes": routine.estimated_minutes,
                    "position": position,
                    "i18n": hindi(routine_overlays.get(routine.id), "focus"),
                }
                for position, routine in enumerate(program.routines)
            ]
        routines = await self.load_routines(routine_rows, plan_ids)

        exercise_rows: list[Row] = []
        for program in programs:
            routine_overlays = {r["id"]: r for r in overlay.get(program.id, {}).get("routines", [])}
            for routine in program.routines:
                if routine.id not in routines:
                    continue
                notes = {
                    e["exercise_id"]: e for e in routine_overlays.get(routine.id, {}).get("exercises", [])
                }
                exercise_rows += [
                    {
                        "routine_id": routines[routine.id],
                        "position": position,
                        "exercise_id": exercises[item.exercise_id],
                        "sets": item.sets,
                        "reps": item.reps,
                        "rest_s": item.rest_s,
                        "notes": item.notes,
                        "i18n": hindi(notes.get(item.exercise_id), "notes"),
                    }
                    for position, item in enumerate(routine.exercises)
                ]
        exercise_table = table_of(WorkoutPlanExercise)
        await self.upsert(exercise_table, exercise_rows, ["routine_id", "position"])
        await self.remove_others(
            exercise_table,
            exercise_table.c.routine_id.in_(list(routines.values())),
            ["routine_id", "position"],
            [(row["routine_id"], row["position"]) for row in exercise_rows],
        )

        schedule_rows = [
            {
                "plan_id": plans[program.id],
                "weekday": day.day,
                "routine_id": routines.get(day.routine_id) if day.routine_id else None,
            }
            for program in programs
            for day in program.schedule
        ]
        schedule_table = table_of(WorkoutPlanSchedule)
        await self.upsert(schedule_table, schedule_rows, ["plan_id", "weekday"])
        await self.remove_others(
            schedule_table,
            schedule_table.c.plan_id.in_(plan_ids),
            ["plan_id", "weekday"],
            [(row["plan_id"], row["weekday"]) for row in schedule_rows],
        )

    async def load_routines(self, rows: list[Row], plan_ids: list[uuid.UUID]) -> dict[str, uuid.UUID]:
        """Upserts the seeded programs' routines and archives the ones the files dropped (never deleted:
        logged workouts keep the id). A key another program owns, or an archived one, is left alone and
        reported: the seed never moves or revives a routine. Returns key → id of the routines that landed."""
        table = table_of(WorkoutPlanRoutine)
        # `excluded` is the row the seed tried to insert.
        same_plan = table.c.plan_id == literal_column("excluded.plan_id")
        only_if = and_(same_plan, table.c.archived_at.is_(None))
        await self.upsert(table, rows, ["key"], only_if=only_if, conflict_where=table.c.key.is_not(None))
        keys = [row["key"] for row in rows]
        archived = await self.conn.execute(
            update(table)
            .where(table.c.plan_id.in_(plan_ids), table.c.archived_at.is_(None), table.c.key.not_in(keys))
            .values(archived_at=func.now(), position=None, updated_at=func.now())
        )
        self.report.count(table.name, removed=archived.rowcount)
        landed = select(table.c.key, table.c.id).where(
            tuple_(table.c.key, table.c.plan_id).in_([(row["key"], row["plan_id"]) for row in rows]),
            table.c.archived_at.is_(None),
        )
        routines = {key: row_id for key, row_id in await self.conn.execute(landed)}
        self.report.kept_admin_edits += sorted(f"{table.name}/{key}" for key in keys if key not in routines)
        return routines

    # --- foods ---

    async def load_foods(self) -> None:
        overlay = self.data.hindi["foods"]
        food_rows = [
            {
                "key": food.id,
                "display_name": food.display_name,
                "hindi_name": food.hindi_name,
                "diet_tags": food.diet_tags,
                "category": food.category,
                "state": food.state,
                "kcal_100g": food.per_100g.kcal,
                "protein_g_100g": food.per_100g.protein_g,
                "carbs_g_100g": food.per_100g.carbs_g,
                "fat_g_100g": food.per_100g.fat_g,
                "estimate": food.estimate,
                "source": food.source,
                "note": food.note,
                "flag": food.flag,
            }
            for food in self.data.foods
        ]
        foods, open_keys = await self.load_admin_table(NutritionFood, food_rows)

        portion_rows: list[Row] = []
        for food in self.data.foods:
            if food.id not in open_keys:
                continue
            labels = {p["id"]: p for p in overlay.get(food.id, {}).get("portions", [])}
            portion_rows += [
                {
                    "food_id": foods[food.id],
                    "key": portion.id,
                    "label": portion.label,
                    "grams": portion.grams,
                    "approx": portion.approx,
                    "basis": portion.basis,
                    "flag": portion.flag,
                    "position": position,
                    "i18n": hindi(labels.get(portion.id), "label"),
                }
                for position, portion in enumerate(food.portions)
            ]
        portion_table = table_of(FoodPortion)
        await self.upsert(portion_table, portion_rows, ["food_id", "key"])
        portion_ids = {
            (food_id, key): portion_id
            for food_id, key, portion_id in await self.conn.execute(
                select(FoodPortion.food_id, FoodPortion.key, FoodPortion.id)
            )
        }

        plan_overlay = self.data.hindi["meal_plans"]
        plan_rows = [
            {
                "key": plan.id,
                "name": plan.name,
                "diet_type": plan.diet_type,
                "modifiers": plan.modifiers,
                "i18n": hindi(plan_overlay.get(plan.id), "name"),
            }
            for plan in self.data.meal_plans
        ]
        plans = await self.load_simple_table(MealPlan, plan_rows)
        item_rows = [
            {
                "meal_plan_id": plans[plan.id],
                "meal": meal,
                "position": position,
                "food_id": foods[item.food_id],
                "portion_id": portion_ids[(foods[item.food_id], item.portion_id)],
                "quantity": item.quantity,
            }
            for plan in self.data.meal_plans
            for meal, items in plan.meals.items()
            for position, item in enumerate(items)
        ]
        item_table = table_of(MealPlanItem)
        await self.upsert(item_table, item_rows, ["meal_plan_id", "meal", "position"])
        await self.remove_others(
            item_table,
            item_table.c.meal_plan_id.in_([plans[plan.id] for plan in self.data.meal_plans]),
            ["meal_plan_id", "meal", "position"],
            [(row["meal_plan_id"], row["meal"], row["position"]) for row in item_rows],
        )
        # After the meal plan items, which may have pointed at a portion that is going.
        await self.remove_others(
            portion_table,
            portion_table.c.food_id.in_([foods[key] for key in open_keys]),
            ["food_id", "key"],
            [(row["food_id"], row["key"]) for row in portion_rows],
        )

    # --- store products, featured ---

    async def load_subscription_products(self) -> None:
        rows = [
            {
                "key": price.id,
                "plan": "premium",
                "period": price.period,
                # An example price, labelled as one (subscription.json); the stores show the real one.
                "example_amount_inr": price.amount_inr,
                "active": True,
            }
            for price in self.data.premium_prices
        ]
        await self.upsert(table_of(SubscriptionProduct), rows, ["key"])

    async def load_featured_items(self) -> None:
        """Featured slots belong to the admin once they exist; the files only fill an empty table."""
        if await self.conn.scalar(select(func.count()).select_from(FeaturedItem)):
            return
        rows = [
            {"slot": item.slot, "item_key": item.item_id, "start_on": item.start, "end_on": item.end}
            for item in self.data.featured
        ]
        if rows:
            await self.conn.execute(insert(FeaturedItem).values(rows))
        self.report.count("featured_items", inserted=len(rows))

    # --- bookkeeping ---

    async def report_rows_not_in_files(self) -> None:
        in_files: dict[Any, list[str]] = {
            MuscleGroup: [row.id for row in self.data.groups],
            AnatomicalMuscle: [row.id for row in self.data.muscles],
            Equipment: [row.id for row in self.data.equipment],
            WorkoutCategory: [row.id for row in self.data.categories],
            Exercise: [row.id for row in self.data.exercises],
            WorkoutPlan: [row.id for row in self.data.programs],
            NutritionFood: [row.id for row in self.data.foods],
            MealPlan: [row.id for row in self.data.meal_plans],
            SubscriptionProduct: [row.id for row in self.data.premium_prices],
        }
        for model, keys in in_files.items():
            query = (
                select(model.key).where(model.key.is_not(None), model.key.not_in(keys)).order_by(model.key)
            )
            extra = list(await self.conn.scalars(query))
            if extra:
                self.report.not_in_files[model.__tablename__] = extra

    async def bump_catalog_version(self) -> int:
        """Phones and caches see a new version (ETag) only when something changed. One statement, so two
        writers (a seed and an admin publish) can't both write the same number."""
        statement = (
            insert(Configuration)
            .values(key=ConfigKey.CATALOG_VERSION, value=1)
            .on_conflict_do_update(
                index_elements=["key"],
                set_={
                    "value": func.to_jsonb(cast(Configuration.value, Integer) + 1),
                    "updated_at": func.now(),
                },
            )
            .returning(Configuration.value)
        )
        return int(await self.conn.scalar(statement))


async def load_catalogue(conn: AsyncConnection, data: SeedData) -> Report:
    return await Loader(conn, data).run()


async def load_store_product_ids(
    conn: AsyncConnection, play: dict[str, str], app_store: dict[str, str]
) -> None:
    """The stores' product ids come from env (PLAY_PRODUCT_IDS, APPSTORE_PRODUCT_IDS), not the files
    (DATA_MODEL §17): `{"monthly": "<store product id>", ...}`. A product left out keeps what it has."""
    known = set(await conn.scalars(select(SubscriptionProduct.key)))
    unknown = sorted((play.keys() | app_store.keys()) - known)
    if unknown:
        raise SeedError([f"PLAY_PRODUCT_IDS / APPSTORE_PRODUCT_IDS: no product {key!r}" for key in unknown])
    for column, ids in (("play_product_id", play), ("app_store_product_id", app_store)):
        for key, product_id in ids.items():
            await conn.execute(
                update(SubscriptionProduct)
                .where(SubscriptionProduct.key == key)
                .values({column: product_id, "updated_at": func.now()})
            )


async def load_demo_account(conn: AsyncConnection, data: SeedData, password_hash: str) -> bool:
    """`--with-demo`: a verified demo account with its profile and settings (dev and staging only).
    Returns False when it already exists. Its history, measurements, routines and favourites arrive with the
    phases that add those tables (3 and 5)."""
    if await conn.scalar(select(User.id).where(User.email == DEMO_EMAIL)):
        return False
    demo = data.demo
    user_id = await conn.scalar(
        insert(User)
        .values(email=DEMO_EMAIL, email_verified_at=func.now(), password_hash=password_hash)
        .returning(User.id)
    )
    active_plan_id = None
    if demo.active_program_id:
        active_plan_id = await conn.scalar(
            select(WorkoutPlan.id).where(WorkoutPlan.key == demo.active_program_id)
        )
    await conn.execute(
        insert(Profile).values(
            user_id=user_id, full_name=demo.user.name, units=demo.user.units, active_plan_id=active_plan_id
        )
    )
    await conn.execute(
        insert(UserSettings).values(
            user_id=user_id, theme=demo.settings.theme, language=demo.settings.language
        )
    )
    return True
