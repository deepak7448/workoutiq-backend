"""The admin's TypeScript types (workoutiq-admin src/shared) against the server's OpenAPI schemas for the
phase 9 admin API (API.md §19). Field names must match, apart from the changes the admin still has to make
(ADMIN_CHANGES, in the phase 9 brief for admin-web-engineer); that list only shrinks."""

import re
from pathlib import Path
from typing import Any

import pytest

from app.core.config import Settings
from app.main import create_app
from tests.contract.test_admin_config_contract import DATA_TS, TYPES_TS, ts_fields
from tests.contract.test_docs_drift import API_MD, METHODS, section

pytestmark = pytest.mark.contract


def drift(owner: str, why: str) -> pytest.MarkDecorator:
    return pytest.mark.xfail(strict=True, reason=f"DRIFT ({owner}): {why}")


ADMIN_TS = DATA_TS.parent / "admin.ts"

# (admin file, admin type, server schema)
PAIRS = [
    (DATA_TS, "AdminUser", "AdminUser"),
    (TYPES_TS, "DashboardData", "DashboardData"),
    (TYPES_TS, "Kpi", "Kpi"),
    (TYPES_TS, "AuditRow", "AuditRow"),
    (TYPES_TS, "ReportView", "ReportView"),
    (TYPES_TS, "Lookups", "Lookups"),
    (ADMIN_TS, "AdminExercise", "AdminExercise"),
    (ADMIN_TS, "AdminProgram", "AdminProgram"),
    (DATA_TS, "Routine", "Routine"),
    (DATA_TS, "FeaturedItem", "FeaturedEntry"),
    (DATA_TS, "Food", "Food"),
    (DATA_TS, "Portion", "Portion"),
    (ADMIN_TS, "Muscle", "AdminMuscle"),
    (TYPES_TS, "MuscleSummary", "MuscleSummary"),
    (DATA_TS, "Subscriber", "Subscriber"),
    (TYPES_TS, "SubscriptionsData", "SubscriptionsData"),
    (TYPES_TS, "MediaRow", "MediaRow"),
    (ADMIN_TS, "MediaSlot", "AdminMediaSlot"),
    (ADMIN_TS, "MediaFileVersion", "MediaFileVersion"),
    (ADMIN_TS, "MediaSummary", "MediaSummary"),
]
# Admin type → (fields the admin drops, fields it adds). The server has no country or demo flag for a
# person, reports the stores' truth for subscribers (no prices), and has no 3D meshes (DECISIONS D-22: the
# admin reads them from its own bundled model).
ADMIN_CHANGES = {
    "AdminUser": ({"country", "demo_user"}, set()),
    "MuscleSummary": ({"meshes"}, set()),
    # The muscle's last change (user decision 2026-12-26), being added on the admin side.
    "Subscriber": (
        {"amount_inr", "example_price", "price_id", "started_on"},
        {"display_name", "product_key", "sandbox", "started_at"},
    ),
}


def admin_fields(file: Path, name: str) -> set[str]:
    """The type's top-level fields, with those of the interface it extends."""
    source = file.read_text()
    found = re.search(rf"interface {name} extends (\w+) \{{", source)
    if not found:
        return ts_fields(file, name)
    own, depth = "", 1
    for char in source[found.end() :]:
        depth += {"{": 1, "}": -1}.get(char, 0)
        if depth == 0:
            break
        if depth == 1:
            own += char
    # The bases (Exercise, Program, AuditEntry, Report, Muscle) are the shared data types.
    return ts_fields(DATA_TS, data_name(source, found.group(1))) | set(re.findall(r"(\w+)\??:", own))


def data_name(source: str, base: str) -> str:
    """A shared data type's own name, when the file imports it under another (`Muscle as MuscleRecord`)."""
    alias = re.search(rf"(\w+) as {base}\b", source)
    return alias.group(1) if alias else base


@pytest.mark.parametrize(("file", "name", "schema"), PAIRS, ids=[pair[1] for pair in PAIRS])
def test_admin_types_match_the_server(settings: Settings, file: Path, name: str, schema: str) -> None:
    schemas = create_app(settings).openapi()["components"]["schemas"]
    server = set((schemas.get(schema) or schemas[f"{schema}-Output"])["properties"])
    dropped, added = ADMIN_CHANGES.get(name, (set(), set()))

    assert server == (admin_fields(file, name) - dropped) | added


# --- every AdminApi method has its route (API.md §19) ---

CONTENT_TS = TYPES_TS.parent.parent / "domain" / "content.ts"
# Client-side only: read from storage, or a listener.
NO_ROUTE = {"auth.session", "auth.subscribe"}


def server_methods() -> set[str]:
    """AdminApi methods that need a route: not client-side, and not the 3D model, which the admin now
    ships itself (DECISIONS D-22; test_the_admin_api_has_no_3d_model_methods)."""
    return {name for name in admin_api_methods() if not name.startswith("anatomy.")} - NO_ROUTE


def without_comments(source: str) -> str:
    return re.sub(r"//[^\n]*", "", re.sub(r"/\*.*?\*/", "", source, flags=re.S))


def body_after(source: str, start: int) -> str:
    """The text of the `{…}` block that opens just before `start`."""
    depth = 1
    for end in range(start, len(source)):
        depth += {"{": 1, "}": -1}.get(source[end], 0)
        if depth == 0:
            return source[start:end]
    raise AssertionError("unbalanced braces")


def admin_api_methods() -> dict[str, str]:
    """`users.list` → its TS return type, for every method of the AdminApi interface (one per line)."""
    source = without_comments(TYPES_TS.read_text())
    start = source.index("export interface AdminApi {") + len("export interface AdminApi {")
    methods, group = {}, ""
    for line in body_after(source, start).splitlines():
        opens = re.match(r"  (\w+): \{$", line)
        if opens:
            group = opens.group(1)
            continue
        if line.startswith("  }"):
            group = ""
            continue
        one_line = re.match(r"  (\w+): \{ (.*) \};$", line)  # `dashboard: { get(…): Promise<…> };`
        prefix, text = one_line.groups() if one_line else (group, line)
        method = re.match(r" *(\w+)[<(].*?\):\s*(.*?);?$", text)
        if method:
            methods[f"{prefix}.{method.group(1)}" if prefix else method.group(1)] = method.group(2)
    return methods


def documented_admin_routes() -> dict[str, tuple[str, str]]:
    """API.md §19 rows: `users.list` → ("GET", "/api/v1/admin/users"). A row naming two methods is two rows:
    `media.list` / `get` has a second path (`/v1/admin/media/{exercise_id}`)."""
    rows = {}
    for line in section(API_MD, "19").splitlines():
        found = re.match(rf"\| `([\w.]+)`(?: / `(\w+)`)? \| ({METHODS}) `(/v1/[^`?\s]+)[^`]*`", line)
        if found:
            first, second, method, path = found.groups()
            rows[first] = (method, "/api" + path)
            if second:
                paths = re.findall(r"`(/v1/[^`?]+)[^`]*`", line)
                rows[f"{first.split('.')[0]}.{second}"] = (method, "/api" + paths[-1])
    return rows


def any_params(path: str) -> str:
    return re.sub(r"\{\w+\}", "{}", path)


def test_api_md_lists_every_admin_api_method() -> None:
    assert server_methods() == set(documented_admin_routes())


def test_the_admin_api_has_no_3d_model_methods() -> None:
    """DECISIONS D-22: the server has no 3D model."""
    assert {name for name in admin_api_methods() if name.startswith("anatomy.")} == set()


@pytest.mark.parametrize("method_name", sorted(server_methods()))
def test_every_admin_api_method_has_its_route(openapi: dict[str, Any], method_name: str) -> None:
    method, documented = documented_admin_routes()[method_name]
    paths = openapi["paths"]
    built = {(verb.upper(), any_params(path)) for path, operations in paths.items() for verb in operations}

    assert (method, any_params(documented)) in built


# --- field types the admin reads (names are checked above) ---


def ts_types(file: Path, name: str) -> dict[str, str]:
    """`interface Name [extends Base] { … }` or `type Name = { … }` → {field: TS type}; an optional field
    (`name?:`) gets `| undefined`. Bases are the shared data types."""
    source = without_comments(file.read_text())
    found = re.search(rf"(?:interface {name}(?: extends (\w+))?|type {name} =) \{{", source)
    assert found, f"{name} not found in {file.name}"
    fields = ts_types(DATA_TS, data_name(file.read_text(), found.group(1))) if found.group(1) else {}
    part, depth = "", 0
    for char in body_after(source, found.end()) + ";":
        depth += {"{": 1, "}": -1, "<": 1, ">": -1, "(": 1, ")": -1}.get(char, 0)
        if char not in ";\n" or depth:
            part += char
            continue
        field = re.match(r"\s*(\w+)(\??):\s*(.+)", part, flags=re.S)
        if field:
            fields[field.group(1)] = field.group(3).strip() + (" | undefined" if field.group(2) else "")
        part = ""
    return fields


def server_schema(openapi: dict[str, Any], name: str) -> dict[str, Any]:
    schemas = openapi["components"]["schemas"]
    found: dict[str, Any] = schemas.get(name) or schemas[f"{name}-Output"]
    return found


def nullable(prop: dict[str, Any]) -> bool:
    return any(option.get("type") == "null" for option in prop.get("anyOf", []))


@pytest.mark.parametrize(("file", "name", "schema"), PAIRS, ids=[pair[1] for pair in PAIRS])
def test_the_admin_accepts_every_null_the_server_sends(
    openapi: dict[str, Any], file: Path, name: str, schema: str
) -> None:
    """User decision 2026-12-11: the server keeps its nulls; the admin's types are nullable."""
    admin = ts_types(file, name)
    properties = server_schema(openapi, schema)["properties"]

    refused = {
        field
        for field, prop in properties.items()
        if nullable(prop) and field in admin and not re.search(r"\bnull\b|undefined", admin[field])
    }

    assert refused == set()


def test_growing_lists_read_pages() -> None:
    """API.md §19: people, audit and reports grow without bound, so their screens read pages."""
    methods = admin_api_methods()
    growing = ("users.list", "audit.list", "reports.list")

    assert {name for name in growing if methods[name].endswith("[]>")} == set()


def page_methods() -> list[str]:
    return sorted(name for name, answer in admin_api_methods().items() if answer.startswith("Promise<Page<"))


@pytest.mark.parametrize("method_name", page_methods())
def test_paged_methods_read_the_server_page(openapi: dict[str, Any], method_name: str) -> None:
    """API.md §19 "Lists": every admin list answers `{items, next_cursor, total}`."""
    method, path = documented_admin_routes()[method_name]
    operation = openapi["paths"][path][method.lower()]
    page_ref = operation["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
    page = server_schema(openapi, page_ref.rsplit("/", 1)[1])

    assert method == "GET"
    assert set(page["properties"]) == set(ts_types(TYPES_TS, "Page<T>"))


def test_the_admin_never_reads_a_whole_list() -> None:
    """User 2026-12-25: the admin searches and pages on the server; no method follows every page."""
    assert [name for name in admin_api_methods() if name.endswith(".all")] == []


def test_subscribers_are_a_page() -> None:
    assert not ts_types(TYPES_TS, "SubscriptionsData")["subscribers"].endswith("[]")


@pytest.mark.parametrize("name", ["DashboardData", "SubscriptionsData"])
def test_sample_is_a_boolean(name: str) -> None:
    """API.md §19 note: the real API sends `sample: false`."""
    assert ts_types(TYPES_TS, name)["sample"] == "boolean"


def test_usage_counts_custom_routines(openapi: dict[str, Any]) -> None:
    """API.md §19 exercises.usage: a count, because custom routine names are personal."""
    assert server_schema(openapi, "ExerciseUsage")["properties"]["custom"]["type"] == "integer"
    assert ts_types(CONTENT_TS, "ExerciseUsage")["custom"] == "number"


def test_audit_report_has_no_reporter_name(openapi: dict[str, Any]) -> None:
    """API.md §19: audit rows never name an app user."""
    assert set(server_schema(openapi, "AuditReport")["properties"]) == {"type"}
    assert "reporter_name" not in ts_types(TYPES_TS, "AuditRow")["report"]


def test_subscription_plans_are_store_products(openapi: dict[str, Any]) -> None:
    """API.md §15/§20: a plan is `{id, products}`; prices and names come from the stores."""
    assert set(ts_types(DATA_TS, "SubscriptionPlan")) == set(
        server_schema(openapi, "SubscriptionPlan")["properties"]
    )


# Admin input type → server body schema (request field names).
INPUTS = [
    (CONTENT_TS, "MuscleInput", "MuscleInput"),
    (CONTENT_TS, "MappingInput", "Mapping"),
    (CONTENT_TS, "FoodInput", "FoodInput"),
]


@pytest.mark.parametrize(("file", "name", "schema"), INPUTS, ids=[pair[1] for pair in INPUTS])
def test_admin_inputs_match_the_server_bodies(
    openapi: dict[str, Any], file: Path, name: str, schema: str
) -> None:
    schemas = openapi["components"]["schemas"]
    server = set((schemas.get(schema) or schemas[f"{schema}-Input"])["properties"])

    assert set(ts_types(file, name)) == server
