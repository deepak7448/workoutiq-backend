"""OpenAPI (what the server says) against API.md and ARCHITECTURE §12 (what the apps were promised).

Error codes and field keys against API.md §2 are checked in tests/unit/test_messages.py."""

import json
import re
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.contract

BACKEND = Path(__file__).resolve().parents[2]
API_MD = (BACKEND / "docs" / "API.md").read_text()
ARCHITECTURE_MD = (BACKEND / "docs" / "ARCHITECTURE.md").read_text()
METHODS = "GET|POST|PUT|PATCH|DELETE"

# Rows of API.md §3, §5 and §17 that belong to later phases (BUILD_PLAN.md).
NOT_YET_BUILT = {
    ("POST", "/api/v1/auth/apple"),  # phase 1b, D-7
}
# Rows of API.md §6, §7 and §10 that phase 2 builds: the public catalogue reads.
PHASE_2_SECTIONS = ("6", "7", "10")
LATER_PHASES = re.compile(r"/me/|/nutrition/(meals|water|summary)")
# API.md §6 "Not built yet: `popular=`" (needs logged workouts, phase 3 or later).
NOT_YET_BUILT_FILTERS = {("/api/v1/exercises", "popular")}
PAGE_PARAMS = {"limit", "cursor"}

# OpenAPI schema → where API.md lists its fields (the first `{…}` after this text; `Base + {…}` adds Base's).
DOCUMENTED_OBJECTS = {
    "Me": "\nMe ",
    "Profile": "\nProfile ",
    "Settings": "\nSettings ",
    "Tokens": "`Tokens` = ",
    "SignedIn": "`{email, password}` → 200 `",
    "AdminSession": "`Session` ",
    "VerificationSent": "→ **202** `",
    "ConsentList": "GET → 200 `",
    "Consent": "`Consent` ",
    "AppConfig": "\nAppConfig ",
    "PublicLimits": "\nPublicLimits ",
    "WorkoutLimits": "\nWorkoutLimits ",
    "Limits": "\nLimits ",
    "DailyLimits": "\nDailyLimits ",
    "ClientNames": "\nClientNames ",
    "ImageSizes": "\nImageSizes ",
    "Plans": "\nPlans ",
    "Uploads": "\nUploads ",
    "AdminConfig": "\nAdminConfig ",
    "ConfigValues": "\nConfigValues ",
    "Range": "\nRange ",
    "ConfigUpdate": "\nConfigUpdate ",
    "Muscle": "\nMuscle ",
    "MuscleGroup": "\nMuscleGroup ",
    "Equipment": "\nEquipment ",
    "WorkoutCategory": "\nWorkoutCategory ",
    "ExerciseCard": "\nExerciseCard ",
    "Exercise": "\nExercise ",
    "ProgramCard": "\nProgramCard ",
    "Program": "\nProgram ",
    "ScheduleDay": "schedule = [",
    "Routine": "routines = [",
    "Food": "\nFood ",
    "Per100g": "per_100g = ",
    "Portion": "portions = [",
    "MealPlan": "\nMealPlan ",
    "MealItem": "dinner: [",
    "CatalogMeta": "| `/v1/meta/catalog` | → 200 `",
    "CatalogSnapshot": "\nCatalogSnapshot ",
    "CatalogExercise": "\nCatalogExercise ",
    "CatalogMapping": "\nCatalogMapping ",
    "Workout": "\nWorkout ",
    "WorkoutExercise": "duration_s, notes,\n               exercises: [",
    "Set": "\nSet ",
    "SyncedSets": "\nSyncedSets ",
    "SyncedSet": "\nSyncedSets    {workout_id, sets: [",
    "WorkoutSummary": "\nWorkoutSummary ",
    "HeartRateSummary": "\nHeartRateSummary ",
    "ImportedWorkout": "\nImportedWorkout ",
    "ActivitySyncResult": "\nActivitySyncResult ",
    "Rejected": "\nRejected ",
    "ActivityTotals": "\nActivityTotals ",
    "DailySummary": "\nDailySummary ",
    "ActivityPeriod": "\nActivityPeriod ",
    "ActivitySession": "\nActivitySession ",
    "ConnectedHealthSource": "\nConnectedHealthSource ",
    "ActivityGoal": "\nActivityGoal ",
    "SyncStatus": "| `/v1/activity/sync/status` | U | → 200 `",
    "ConnectionList": "| `/v1/health-connections` | U | → 200 `",
    "GoalList": "| `/v1/activity/goals` | U | → 200 `",
    "HealthConnectionUpdate": "| `/v1/health-connections/{platform}` | U | `",
    "GoalUpdate": "| `/v1/activity/goals/{goal_id}` | U | `",
    "GoalCreate": "| POST | `/v1/activity/goals` | U | `",
    # Phase 5
    "Goals": "\nGoals ",
    "ActiveProgram": "\nActiveProgram ",
    "UploadRequest": "`UploadRequest ",
    "PhotoUploadRequest": "`PhotoUploadRequest ",
    "Upload": "\nUpload ",
    "CustomRoutine": "\nCustomRoutine ",
    "CustomRoutineExercise": "\nCustomRoutineExercise ",
    "RoutineUpload": "`RoutineUpload ",
    "RoutineExerciseUpload": "source_routine_id?, created_at?, exercises: [",
    "LoggedMeal": "\nMeal ",
    "MealUpload": "`MealUpload ",
    "MealList": "\nMealList ",
    "DayTotals": "\nDayTotals ",
    "WaterDay": "\nWaterDay ",
    "WaterUpdate": "`WaterUpdate ",
    "NutritionSummary": "\nNutritionSummary ",
    "MeasurementUpload": "`MeasurementUpload ",
    "BodyMeasurement": "\nBodyMeasurement ",
    "ProgressPhoto": "\nProgressPhoto ",
    "Progress": "\nProgress ",
    "WeekStats": "\nWeekStats ",
    "Consistency": "\nConsistency ",
    "WeightTrend": "\nWeightTrend ",
    "WeightPoint": "\nWeightPoint ",
    "StrengthSeries": "\nStrengthSeries ",
    "E1rmPoint": "\nE1rmPoint ",
    "PersonalRecord": "\nPersonalRecord ",
    "Recovery": "\nRecovery ",
    "MuscleRecovery": "\nMuscleRecovery ",
    # Phase 6
    "CoachLimits": "\nCoachLimits ",
    "ChatRequest": "`ChatRequest ",
    "Conversation": "\nConversation ",
    "CoachMessage": "\nCoachMessage ",
    "CoachUsage": "\nCoachUsage ",
    # Phase 7
    "NotificationPrefs": "\nNotificationPrefs ",
    "SavedNotificationPrefs": "\nSavedNotificationPrefs ",
    # Phase 8
    "Subscription": "\nSubscription  ",
    "SubscriptionPlan": "\nSubscriptionPlan ",
    "StoreProduct": "\nStoreProduct ",
    "PurchaseProof": "`PurchaseProof ",
    "RestoreRequest": "`RestoreRequest ",
    # Phase 10
    "DataExport": "\nDataExport ",
    "AccountDeletion": "\nAccountDeletion ",
    "AccountDeletionRequest": "`AccountDeletionRequest ",
    "Retention": "\nRetention ",
    "GrievanceContact": "\nGrievanceContact ",
    "PublicGrievanceContact": "\nPublicGrievanceContact ",
    # Own exercises and foods (2026-12-24)
    "OwnExercise": "\nOwnExercise ",
    "OwnFood": "\nOwnFood ",
    "OwnItems": "\nOwnItems ",
    # Admin list tools (2026-12-25)
    **{
        name: f"\n{name} "
        for name in (
            "ExercisesSummary",
            "ProgramsSummary",
            "FoodsSummary",
            "UsersSummary",
            "ReportsSummary",
            "BulkRequest",
            "BulkResult",
            "BulkOutcome",
            "ImportPreview",
            "ImportCounts",
            "ImportRow",
            "SearchHit",
            "NotificationsPage",
            "AdminNotification",
        )
    },
}
# Request bodies written in API.md as `Name {` blocks, one field per line: name → section.
DOCUMENTED_REQUESTS = {
    "WorkoutUpload": "4",
    "SetUpload": "4",
    "ImportedUpload": "4",
    "HeartRateUpload": "4",
    "ActivitySync": "9",
    "DayTotal": "9",
    "SessionUpload": "9",
    "OwnExerciseUpload": "7",
    "OwnFoodUpload": "10",
}


def section(text: str, number: str) -> str:
    start = text.index(f"\n## {number}. ")
    end = text.find("\n## ", start + 1)
    return text[start : end if end != -1 else None]  # the last section runs to the end


def documented_routes(text: str) -> set[tuple[str, str]]:
    """Table rows like `| POST | `/v1/auth/login` |` and `GET `/v1/me/consents` / POST `/v1/me/consents``."""
    routes: set[tuple[str, str]] = set()
    for line in text.splitlines():
        if line.startswith("|"):
            for method, path in re.findall(rf"({METHODS})\b[\s|]*`(/v1/[^`?\s]+)", line):
                routes.add((method, "/api" + path))
    return routes


def built_routes(openapi: dict[str, Any]) -> set[tuple[str, str]]:
    return {
        (method.upper(), path)
        for path, operations in openapi["paths"].items()
        if path.startswith("/api/")
        for method in operations
    }


def documented_fields(marker: str) -> dict[str, str]:
    """`{id, role: user|admin, …}` after `marker` in API.md → {"id": "", "role": "user|admin", …}. Nested
    `{…}` / `[…]` belong to the field before them and are skipped."""
    start = API_MD.index(marker) + len(marker)
    brace = API_MD.index("{", start)
    fields = {}
    base = re.match(r"\s*(\w+) \+", API_MD[start:brace])  # `DailySummary  ActivityTotals + {…}`
    if base:
        fields = documented_fields(DOCUMENTED_OBJECTS[base.group(1)])
    for part in top_level(API_MD[brace:]).split(","):
        name, _, kind = part.partition(":")
        fields[re.findall(r"\w+", name)[0]] = kind.strip()  # also `id (key)` and `routine_id|null`
    return fields


def top_level(text: str) -> str:
    """The text inside the `{…}` that `text` starts with, without anything nested deeper."""
    kept, depth = "", 0
    for char in text:
        if char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
            if depth == 0:
                return kept
        elif depth == 1:
            kept += char
    raise AssertionError("unbalanced braces in API.md")


def enum_of(prop: dict[str, Any]) -> set[str] | None:
    for option in [prop, *prop.get("anyOf", [])]:
        if "enum" in option:
            return set(option["enum"])
    return None


def test_every_built_route_is_in_api_md(openapi: dict[str, Any]) -> None:
    assert built_routes(openapi) - documented_routes(API_MD) == set()


def test_every_phase_1_route_in_api_md_is_built(openapi: dict[str, Any]) -> None:
    phase_1 = set().union(*(documented_routes(section(API_MD, number)) for number in ("3", "5", "17")))

    assert phase_1 - NOT_YET_BUILT - built_routes(openapi) == set()


def test_every_phase_2_catalogue_read_in_api_md_is_built(openapi: dict[str, Any]) -> None:
    rows = set().union(*(documented_routes(section(API_MD, number)) for number in PHASE_2_SECTIONS))
    catalogue_reads = {
        (method, path) for method, path in rows if method == "GET" and not LATER_PHASES.search(path)
    }

    assert catalogue_reads - built_routes(openapi) == set()


def documented_filters() -> dict[str, set[str]]:
    """`{path: {"q", "group", …}}` from the `?q=&group=` cell of each phase 2 GET row."""
    filters = {}
    for number in PHASE_2_SECTIONS:
        for line in section(API_MD, number).splitlines():
            row = re.match(r"\| GET \| `(/v1/[^`]+)`", line)
            if row and not LATER_PHASES.search(row.group(1)):
                queries = " ".join(re.findall(r"`(\?[^`]*)`", line))
                filters["/api" + row.group(1)] = set(re.findall(r"[?&](\w+)=", queries))
    return filters


def test_every_sync_route_and_section_8_read_in_api_md_is_built(openapi: dict[str, Any]) -> None:
    """Phase 3 (C1 to C4, history) and phase 4a (C5 to C9, the import and heart-rate lists)."""
    rows = documented_routes(section(API_MD, "4")) | documented_routes(section(API_MD, "8"))

    assert len(rows) >= 13
    assert rows - built_routes(openapi) == set()


@pytest.mark.parametrize(("schema", "number"), DOCUMENTED_REQUESTS.items(), ids=list(DOCUMENTED_REQUESTS))
def test_request_fields_match_api_md(openapi: dict[str, Any], schema: str, number: str) -> None:
    block = re.search(rf"^{schema} {{\n(.*?)^}}", section(API_MD, number), re.DOTALL | re.MULTILINE)
    assert block, f"{schema} not in API.md §{number}"
    documented = set(re.findall(r"^  (\w+):", block.group(1), re.MULTILINE))

    assert set(openapi["components"]["schemas"][schema]["properties"]) == documented


# The reads that restore an account after a log-in: path → query the phone adds, and the page it gets (the
# other answer is the one for the other queries).
RESTORE_READS = {
    "/api/v1/workouts": ("include", "KeysetPage_Workout_"),
    "/api/v1/nutrition/meals": ("cursor", "KeysetPage_LoggedMeal_"),
    "/api/v1/nutrition/water": ("cursor", "KeysetPage_WaterDay_"),
}


@pytest.mark.parametrize("path", RESTORE_READS)
def test_the_restore_reads_are_in_openapi_and_api_md(openapi: dict[str, Any], path: str) -> None:
    query, page = RESTORE_READS[path]
    operation = openapi["paths"][path]["get"]
    answers = operation["responses"]["200"]["content"]["application/json"]["schema"]["anyOf"]

    assert {"limit", query} <= {p["name"] for p in operation["parameters"]}
    assert {"$ref": f"#/components/schemas/{page}"} in answers
    documented = [line for line in API_MD.splitlines() if line.startswith(f"| GET | `{path[4:]}")]
    assert any("include=sets" in line or "next_cursor" in line for line in documented)


def test_every_activity_route_in_api_md_is_built(openapi: dict[str, Any]) -> None:
    """Phase 4b: API.md §9."""
    rows = documented_routes(section(API_MD, "9"))

    assert len(rows) == 13
    assert rows - built_routes(openapi) == set()


def test_catalogue_filters_match_api_md(openapi: dict[str, Any]) -> None:
    for path, documented in documented_filters().items():
        parameters = openapi["paths"][path]["get"].get("parameters", [])
        built = {p["name"] for p in parameters if p["in"] == "query"} - PAGE_PARAMS
        not_built = {name for built_path, name in NOT_YET_BUILT_FILTERS if built_path == path}

        assert built == documented - not_built, path


@pytest.mark.parametrize(("schema", "marker"), DOCUMENTED_OBJECTS.items(), ids=list(DOCUMENTED_OBJECTS))
def test_fields_match_api_md(openapi: dict[str, Any], schema: str, marker: str) -> None:
    properties = openapi["components"]["schemas"][schema]["properties"]
    documented = documented_fields(marker)

    assert set(properties) == set(documented)
    for name, kind in documented.items():
        if re.fullmatch(r"[a-z_]+(\|[a-z_]+)+", kind):  # an enum such as `plan: free|premium`
            assert enum_of(properties[name]) == set(kind.split("|")) - {"null"}, name  # `|null`: nullable


def test_every_route_answers_errors_in_the_one_body(openapi: dict[str, Any]) -> None:
    error_ref = {"$ref": "#/components/schemas/ErrorResponse"}
    for path, operations in openapi["paths"].items():
        if path.startswith("/api/"):
            for method, operation in operations.items():
                schema = operation["responses"]["default"]["content"]["application/json"]["schema"]
                assert schema == error_ref, f"{method.upper()} {path}"


def error_example(doc: str) -> dict[str, Any]:
    block = re.search(r'```json\n(\{\s*"error".*?)\n```', doc, re.DOTALL)
    assert block, "no error example"
    example: dict[str, Any] = json.loads(block.group(1))["error"]
    return example


@pytest.mark.parametrize(
    "doc",
    [
        pytest.param(API_MD, id="API.md §2"),
        pytest.param(ARCHITECTURE_MD, id="ARCHITECTURE §12"),
    ],
)
def test_error_example_matches_the_schema(openapi: dict[str, Any], doc: str) -> None:
    assert set(error_example(doc)) == set(openapi["components"]["schemas"]["ErrorBody"]["properties"])


def test_every_phase_5_route_in_api_md_is_built(openapi: dict[str, Any]) -> None:
    """API.md §11 and §12 whole, and the personal rows of §5, §7 and §10."""
    rows = documented_routes(section(API_MD, "11")) | documented_routes(section(API_MD, "12"))
    for number in ("5", "7", "10"):
        personal = documented_routes(section(API_MD, number))
        rows |= {route for route in personal if LATER_PHASES.search(route[1])}

    assert len(rows) >= 30
    assert rows - built_routes(openapi) == set()


def test_every_phase_6_coach_route_in_api_md_is_built(openapi: dict[str, Any]) -> None:
    rows = documented_routes(section(API_MD, "13"))

    assert len(rows) == 5
    assert rows - built_routes(openapi) == set()


def test_every_phase_7_notifications_route_in_api_md_is_built(openapi: dict[str, Any]) -> None:
    """D-3 = A: preferences only, so §14 lists exactly these two."""
    path = "/api/v1/notifications/preferences"
    rows = documented_routes(section(API_MD, "14"))

    assert rows == {("GET", path), ("PUT", path)}
    assert rows - built_routes(openapi) == set()


def test_every_phase_8_subscription_route_in_api_md_is_built(openapi: dict[str, Any]) -> None:
    rows = documented_routes(section(API_MD, "15"))

    assert len(rows) == 6
    assert rows - built_routes(openapi) == set()
