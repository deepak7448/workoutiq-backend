"""Can the phone read the catalogue API with the models it uses for its bundled JSON today?

The models are Freezed + json_serializable with `field_rename: snake` (workoutiq-mobile/build.yaml), so the
Dart field `daysPerWeek` reads the key `days_per_week`. `fromJson` throws when a required field is missing or
null, or when a value has another type, so both are checked against real API bodies."""

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import Api

pytestmark = pytest.mark.contract

MODELS = Path(__file__).resolve().parents[3] / "workoutiq-mobile" / "lib" / "app" / "data" / "models"
PRIMITIVES: dict[str, tuple[type, ...]] = {
    "String": (str,),
    "bool": (bool,),
    "int": (int, float),  # json_serializable reads a `num` and calls toInt()
    "double": (int, float),
    "dynamic": (object,),
    "SetMethod": (str,),  # Dart enums read their name
}
DRIFT = "DRIFT: the phone model can't read the API body (flutter-engineer, or backend-engineer + API.md §20)"

Pick = Callable[[Any], list[dict[str, Any]]]


def dart_fields(file: str, model: str) -> dict[str, tuple[str, bool]]:
    """`{json_key: (dart_type, optional)}` from `const factory Model({...}) = _Model;`."""
    source = (MODELS / file).read_text()
    found = re.search(rf"factory {model}\(\{{(.*?)\}}\)\s*=\s*_{model};", source, re.DOTALL)
    assert found, f"{model} not found in {file}"
    fields = {}
    for param in split_params(re.sub(r"///.*", "", found.group(1))):
        json_name = re.search(r"@JsonKey\(name: '(\w+)'\)", param)
        declaration = re.sub(r"@\w+\([^)]*\)|\brequired\b", "", param).split()
        dart_type, name = " ".join(declaration[:-1]), declaration[-1]
        key = json_name.group(1) if json_name else re.sub(r"(?<!^)([A-Z])", r"_\1", name).lower()
        fields[key] = (dart_type, "@Default(" in param or dart_type.endswith("?"))
    return fields


def split_params(text: str) -> list[str]:
    """Split at the commas that aren't inside `<…>` or `(…)`."""
    params, depth, current = [], 0, ""
    for char in text:
        if char in "<(":
            depth += 1
        elif char in ">)":
            depth -= 1
        if char == "," and depth == 0:
            params.append(current)
            current = ""
        else:
            current += char
    return [param.strip() for param in [*params, current] if param.strip()]


def fits(dart_type: str, value: Any) -> bool:
    base = dart_type.rstrip("?")
    if base in PRIMITIVES:
        # bool is an int in Python; keep the two apart as Dart does.
        return isinstance(value, PRIMITIVES[base]) and (base == "bool") == isinstance(value, bool)
    if base.startswith("List<"):
        return isinstance(value, list)
    return isinstance(value, dict)  # Map<…> or another model


def problems(file: str, model: str, row: dict[str, Any]) -> set[str]:
    found = set()
    for key, (dart_type, optional) in dart_fields(file, model).items():
        value = row.get(key)
        if value is None and not optional:
            found.add(f"{model}.{key} is required, the API sends {'null' if key in row else 'nothing'}")
        elif value is not None and not fits(dart_type, value):
            found.add(f"{model}.{key} is {dart_type}, the API sends {type(value).__name__}")
    return found


def items(body: Any) -> list[dict[str, Any]]:
    """The rows of a list, a page or a single object."""
    if isinstance(body, list):
        return body
    rows: list[dict[str, Any]] = body.get("items", [body])
    return rows


def nested(field: str) -> Pick:
    return lambda body: [child for row in items(body) for child in row[field]]


def meal_items(plans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [item for plan in plans for meal in plan["meals"].values() for item in meal]


PROGRAM = "/api/v1/programs/full_body_3day"
FOODS = "/api/v1/nutrition/foods?limit=500"
MEAL_PLANS = "/api/v1/nutrition/meal-plans"

CASES = [
    ("catalog.dart", "Muscle", "/api/v1/muscles?limit=500", items),
    ("catalog.dart", "MuscleGroup", "/api/v1/muscle-groups", items),
    ("catalog.dart", "Equipment", "/api/v1/equipment", items),
    ("catalog.dart", "WorkoutCategory", "/api/v1/workout-categories", items),
    pytest.param(
        "catalog.dart",
        "Exercise",
        "/api/v1/exercises/flat_bench_press",
        items,
        marks=pytest.mark.xfail(strict=True, reason=f"{DRIFT}: `media` is an object (flutter-engineer)"),
    ),
    ("program.dart", "Program", PROGRAM, items),
    ("program.dart", "ScheduleDay", PROGRAM, nested("schedule")),
    ("program.dart", "Routine", PROGRAM, nested("routines")),
    ("program.dart", "RoutineExercise", PROGRAM, lambda body: nested("exercises")(body["routines"])),
    ("food.dart", "Portion", FOODS, nested("portions")),
    ("food.dart", "Per100g", FOODS, lambda body: [row["per_100g"] for row in items(body)]),
    ("food.dart", "Food", FOODS, items),
    ("food.dart", "MealPlan", MEAL_PLANS, items),
    ("food.dart", "MealItem", MEAL_PLANS, meal_items),
]


@pytest.mark.parametrize(("file", "model", "path", "pick"), CASES)
async def test_phone_model_reads_the_api(
    catalog_api: Api, file: str, model: str, path: str, pick: Pick
) -> None:
    response = await catalog_api.client.get(path)
    assert response.status_code == 200, response.text

    rows = pick(response.json())
    assert rows
    assert set().union(*(problems(file, model, row) for row in rows)) == set()


@pytest.mark.parametrize(
    ("file", "model"),
    [
        ("catalog.dart", "Muscle"),
        ("catalog.dart", "MuscleGroup"),
        ("catalog.dart", "Equipment"),
        ("catalog.dart", "WorkoutCategory"),
        ("program.dart", "Program"),
        ("program.dart", "ScheduleDay"),
        ("program.dart", "Routine"),
        ("program.dart", "RoutineExercise"),
        ("food.dart", "Food"),
        ("food.dart", "Per100g"),
        ("food.dart", "MealPlan"),
        ("food.dart", "MealItem"),
    ],
)
def test_openapi_never_nulls_a_field_the_phone_requires(
    openapi: dict[str, Any], file: str, model: str
) -> None:
    properties = openapi["components"]["schemas"][model]["properties"]
    nullable = {key for key, prop in properties.items() if {"type": "null"} in prop.get("anyOf", [])}
    required = {key for key, (_, optional) in dart_fields(file, model).items() if not optional}

    assert required & nullable == set()
