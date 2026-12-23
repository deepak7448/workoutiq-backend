"""Reads and checks every seed file in seed_data/ (the copy of fitzone-design/data). Any problem stops the
load before anything is written, and every problem names its file and id."""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from app.core.seed_files import read_seed_json
from app.seed.report import SeedError
from app.seed.schemas import (
    DemoFile,
    EquipmentIn,
    ExerciseIn,
    ExerciseMuscleIn,
    FeaturedItemIn,
    FoodIn,
    MealPlanIn,
    MuscleGroupIn,
    MuscleIn,
    PriceIn,
    ProgramIn,
    WorkoutCategoryIn,
)


@dataclass(frozen=True)
class SeedData:
    groups: list[MuscleGroupIn]
    muscles: list[MuscleIn]
    equipment: list[EquipmentIn]
    categories: list[WorkoutCategoryIn]
    exercises: list[ExerciseIn]
    exercise_muscles: list[ExerciseMuscleIn]
    programs: list[ProgramIn]
    foods: list[FoodIn]
    meal_plans: list[MealPlanIn]
    premium_prices: list[PriceIn]
    featured: list[FeaturedItemIn]
    demo: DemoFile


def read_seed(seed_dir: Path) -> SeedData:
    problems: list[str] = []

    def rows[M: BaseModel](file: str, items: Any, model: type[M]) -> list[M]:
        parsed = []
        for index, item in enumerate(items):
            try:
                parsed.append(model.model_validate(item))
            except ValidationError as exc:
                name = item.get("id", index) if isinstance(item, dict) else index
                for error in exc.errors():
                    path = ".".join(str(part) for part in error["loc"])
                    problems.append(f"{file}[{name}].{path}: {error['msg']}")
        return parsed

    def load(name: str) -> Any:
        return read_seed_json(seed_dir, name)

    foods_file = load("foods.json")
    subscription_plans = load("subscription.json")["plans"]
    if any(plan.get("prices") and plan["id"] != "premium" for plan in subscription_plans):
        problems.append("subscription.json plans: only the premium plan can have prices")
    demo = rows("demo.json", [load("demo.json")], DemoFile)
    if not demo:
        raise SeedError(problems)
    data = SeedData(
        groups=rows("muscle_groups.json", load("muscle_groups.json"), MuscleGroupIn),
        muscles=rows("muscles.json", load("muscles.json"), MuscleIn),
        equipment=rows("equipment.json", load("equipment.json"), EquipmentIn),
        categories=rows("workout_categories.json", load("workout_categories.json"), WorkoutCategoryIn),
        exercises=rows("exercises.json", load("exercises.json"), ExerciseIn),
        exercise_muscles=rows("exercise_muscles.json", load("exercise_muscles.json"), ExerciseMuscleIn),
        programs=rows("programs.json", load("programs.json")["programs"], ProgramIn),
        foods=rows("foods.json", foods_file["foods"], FoodIn),
        meal_plans=rows("foods.json meal_plans", foods_file["meal_plans"]["plans"], MealPlanIn),
        premium_prices=rows(
            "subscription.json",
            [price for plan in subscription_plans for price in plan.get("prices", [])],
            PriceIn,
        ),
        featured=rows(
            "admin_demo.json featured", load("admin_demo.json")["featured"]["items"], FeaturedItemIn
        ),
        demo=demo[0],
    )
    if not problems:
        problems.extend(check_references(data))
    if problems:
        raise SeedError(problems)
    return data


def duplicates(file: str, ids: Iterable[str]) -> list[str]:
    return [f"{file}: id {key!r} appears {n} times" for key, n in Counter(ids).items() if n > 1]


def unknown(file: str, owner: str, field: str, value: str | None, known: set[str]) -> list[str]:
    if value is None or value in known:
        return []
    return [f"{file}[{owner}].{field}: unknown id {value!r}"]


def check_references(data: SeedData) -> list[str]:
    """Every id points at a row that exists (spec §30 mapping tests), and ids are unique per file."""
    groups = {row.id for row in data.groups}
    muscles = {row.id for row in data.muscles}
    equipment = {row.id for row in data.equipment}
    categories = {row.id for row in data.categories}
    exercises = {row.id for row in data.exercises}
    programs = {row.id for row in data.programs}
    foods = {row.id for row in data.foods}
    problems = [
        *duplicates("muscle_groups.json", (row.id for row in data.groups)),
        *duplicates("muscles.json", (row.id for row in data.muscles)),
        *duplicates("equipment.json", (row.id for row in data.equipment)),
        *duplicates("workout_categories.json", (row.id for row in data.categories)),
        *duplicates("exercises.json", (row.id for row in data.exercises)),
        *duplicates("exercises.json slug", (row.slug for row in data.exercises)),
        *duplicates("programs.json", (row.id for row in data.programs)),
        *duplicates("programs.json routines", (r.id for p in data.programs for r in p.routines)),
        *duplicates("foods.json", (row.id for row in data.foods)),
        *duplicates("foods.json meal_plans", (row.id for row in data.meal_plans)),
        *duplicates("subscription.json prices", (row.id for row in data.premium_prices)),
        *duplicates(
            "exercise_muscles.json", (f"{m.exercise_id}/{m.muscle_id}" for m in data.exercise_muscles)
        ),
    ]
    for muscle in data.muscles:
        problems += unknown("muscles.json", muscle.id, "group", muscle.group, groups)
        for related in muscle.related:
            problems += unknown("muscles.json", muscle.id, "related", related, muscles - {muscle.id})
    for exercise in data.exercises:
        for gear in exercise.equipment_ids:
            problems += unknown("exercises.json", exercise.id, "equipment_ids", gear, equipment)
    for mapping in data.exercise_muscles:
        owner = f"{mapping.exercise_id}/{mapping.muscle_id}"
        problems += unknown("exercise_muscles.json", owner, "exercise_id", mapping.exercise_id, exercises)
        problems += unknown("exercise_muscles.json", owner, "muscle_id", mapping.muscle_id, muscles)
    with_primary = {m.exercise_id for m in data.exercise_muscles if m.role == "primary"}
    problems += [
        f"exercise_muscles.json: {key!r} has no primary muscle" for key in sorted(exercises - with_primary)
    ]
    for program in data.programs:
        problems += unknown("programs.json", program.id, "category_id", program.category_id, categories)
        routines = {routine.id for routine in program.routines}
        problems += duplicates(f"programs.json[{program.id}].schedule", (day.day for day in program.schedule))
        for day in program.schedule:
            problems += unknown("programs.json", program.id, f"schedule.{day.day}", day.routine_id, routines)
        for routine in program.routines:
            for step in routine.exercises:
                problems += unknown("programs.json", routine.id, "exercise_id", step.exercise_id, exercises)
    portions = {(food.id, portion.id) for food in data.foods for portion in food.portions}
    for food in data.foods:
        problems += duplicates(f"foods.json[{food.id}].portions", (portion.id for portion in food.portions))
    for plan in data.meal_plans:
        for items in plan.meals.values():
            for item in items:
                problems += unknown("foods.json meal_plans", plan.id, "food_id", item.food_id, foods)
                if item.food_id in foods and (item.food_id, item.portion_id) not in portions:
                    problems.append(
                        f"foods.json meal_plans[{plan.id}]: {item.food_id} has no portion {item.portion_id!r}"
                    )
    sources = {"home_program": programs, "explore_exercise": exercises, "nutrition_food": foods}
    for featured in data.featured:
        problems += unknown(
            "admin_demo.json featured", featured.slot, "item_id", featured.item_id, sources[featured.slot]
        )
        if featured.end < featured.start:
            problems.append(f"admin_demo.json featured[{featured.item_id}]: end is before start")
    problems += unknown("demo.json", "demo", "active_program_id", data.demo.active_program_id, programs)
    return problems
