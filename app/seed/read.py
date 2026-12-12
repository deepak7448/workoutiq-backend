"""Reads and checks every seed file in place (fitzone-design/data, never copied). Any problem stops the load
before anything is written, and every problem names its file and id."""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from app.core.seed_files import read_seed_json
from app.seed.report import SeedError
from app.seed.schemas import (
    AnatomyModelIn,
    DemoFile,
    EquipmentHindi,
    EquipmentIn,
    ExerciseHindi,
    ExerciseIn,
    ExerciseMuscleIn,
    FeaturedItemIn,
    FoodHindi,
    FoodIn,
    MealPlanHindi,
    MealPlanIn,
    MuscleGroupHindi,
    MuscleGroupIn,
    MuscleHindi,
    MuscleIn,
    PriceIn,
    ProgramHindi,
    ProgramIn,
    WorkoutCategoryHindi,
    WorkoutCategoryIn,
)

HINDI_DIR = "i18n/hi_IN"
# Overlay → {id: translated fields}; a nested list (routines, portions) is handled by the loader.
Overlay = dict[str, dict[str, Any]]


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
    anatomy_models: list[AnatomyModelIn]
    premium_prices: list[PriceIn]
    featured: list[FeaturedItemIn]
    demo: DemoFile
    hindi: dict[str, Overlay]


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

    def overlay(name: str, items: list[dict[str, Any]], model: type[BaseModel]) -> Overlay:
        """Checked like the English rows; the loader reads the raw rows."""
        rows(f"{HINDI_DIR}/{name}.json", items, model)
        return by_id(items)

    foods_file = load("foods.json")
    subscription_plans = load("subscription.json")["plans"]
    if any(plan.get("prices") and plan["id"] != "premium" for plan in subscription_plans):
        problems.append("subscription.json plans: only the premium plan can have prices")
    hindi_foods = load(f"{HINDI_DIR}/foods.json")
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
        anatomy_models=rows("anatomy_manifest.json", load("anatomy_manifest.json")["models"], AnatomyModelIn),
        premium_prices=rows(
            "subscription.json",
            [price for plan in subscription_plans for price in plan.get("prices", [])],
            PriceIn,
        ),
        featured=rows(
            "admin_demo.json featured", load("admin_demo.json")["featured"]["items"], FeaturedItemIn
        ),
        demo=demo[0],
        hindi={
            "muscle_groups": overlay(
                "muscle_groups", load(f"{HINDI_DIR}/muscle_groups.json"), MuscleGroupHindi
            ),
            "muscles": overlay("muscles", load(f"{HINDI_DIR}/muscles.json"), MuscleHindi),
            "equipment": overlay("equipment", load(f"{HINDI_DIR}/equipment.json"), EquipmentHindi),
            "workout_categories": overlay(
                "workout_categories", load(f"{HINDI_DIR}/workout_categories.json"), WorkoutCategoryHindi
            ),
            "exercises": overlay("exercises", load(f"{HINDI_DIR}/exercises.json"), ExerciseHindi),
            "programs": overlay("programs", load(f"{HINDI_DIR}/programs.json")["programs"], ProgramHindi),
            "foods": overlay("foods", hindi_foods["foods"], FoodHindi),
            "meal_plans": overlay("foods meal_plans", hindi_foods["meal_plans"]["plans"], MealPlanHindi),
        },
    )
    if not problems:
        problems.extend(check_references(data))
    if problems:
        raise SeedError(problems)
    return data


def by_id(items: list[dict[str, Any]]) -> Overlay:
    # A row without an id was already reported by the check.
    return {item["id"]: item for item in items if isinstance(item, dict) and "id" in item}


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
        *duplicates("anatomy_manifest.json", (row.model_id for row in data.anatomy_models)),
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
    problems += duplicates("anatomy_manifest.json bodies", (model.body for model in data.anatomy_models))
    for model in data.anatomy_models:
        # Reserved for the admin's uploaded versions (services/anatomy_versions.py keep_draft).
        if "_upload_v" in model.model_id:
            problems.append(f"anatomy_manifest.json[{model.model_id}]: ids with '_upload_v' are the admin's")
        problems += duplicates(
            f"anatomy_manifest.json[{model.model_id}] mesh_name", (s.mesh_name for s in model.structures)
        )
        for structure in model.structures:
            problems += unknown(
                "anatomy_manifest.json", structure.mesh_name, "structure_id", structure.structure_id, muscles
            )
    sources = {"home_program": programs, "explore_exercise": exercises, "nutrition_food": foods}
    for featured in data.featured:
        problems += unknown(
            "admin_demo.json featured", featured.slot, "item_id", featured.item_id, sources[featured.slot]
        )
        if featured.end < featured.start:
            problems.append(f"admin_demo.json featured[{featured.item_id}]: end is before start")
    problems += unknown("demo.json", "demo", "active_program_id", data.demo.active_program_id, programs)
    problems += check_overlays(data)
    return problems


def check_overlays(data: SeedData) -> list[str]:
    """A Hindi overlay may leave rows out (English is the fallback) but can't name a row that isn't there."""
    known = {
        "muscle_groups": {row.id for row in data.groups},
        "muscles": {row.id for row in data.muscles},
        "equipment": {row.id for row in data.equipment},
        "workout_categories": {row.id for row in data.categories},
        "exercises": {row.id for row in data.exercises},
        "programs": {row.id for row in data.programs},
        "foods": {row.id for row in data.foods},
        "meal_plans": {row.id for row in data.meal_plans},
    }
    problems = [
        f"{HINDI_DIR}/{name}.json[{key}]: no such id in the English file"
        for name, overlay in data.hindi.items()
        for key in overlay
        if key not in known[name]
    ]
    programs = f"{HINDI_DIR}/programs.json"
    for program in data.programs:
        routines = {routine.id: routine for routine in program.routines}
        for routine in data.hindi["programs"].get(program.id, {}).get("routines") or []:
            problems += unknown(programs, program.id, "routines.id", routine["id"], set(routines))
            steps = (
                {step.exercise_id for step in routines[routine["id"]].exercises}
                if routine["id"] in routines
                else set()
            )
            for step in routine.get("exercises") or []:
                problems += unknown(
                    programs, routine["id"], "exercises.exercise_id", step["exercise_id"], steps
                )
    for food in data.foods:
        portions = {portion.id for portion in food.portions}
        for portion in data.hindi["foods"].get(food.id, {}).get("portions") or []:
            problems += unknown(f"{HINDI_DIR}/foods.json", food.id, "portions.id", portion["id"], portions)
    return problems
