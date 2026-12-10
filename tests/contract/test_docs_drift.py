"""OpenAPI (what the server says) against API.md and ARCHITECTURE §12 (what the apps were promised).

Error codes and field keys against API.md §2 are checked in tests/unit/test_messages.py."""

import json
import re
from pathlib import Path
from typing import Any

import pytest

from app.core.config import Settings
from app.main import create_app

pytestmark = pytest.mark.contract

BACKEND = Path(__file__).resolve().parents[2]
API_MD = (BACKEND / "docs" / "API.md").read_text()
ARCHITECTURE_MD = (BACKEND / "docs" / "ARCHITECTURE.md").read_text()
METHODS = "GET|POST|PUT|PATCH|DELETE"

# Rows of API.md §3, §5 and §17 that belong to later phases (BUILD_PLAN.md).
NOT_YET_BUILT = {
    ("POST", "/api/v1/auth/google"),  # phase 1b, D-7
    ("POST", "/api/v1/auth/apple"),  # phase 1b, D-7
    ("PUT", "/api/v1/me/goals"),  # phase 5
    ("PUT", "/api/v1/me/active-program"),  # phase 5
    ("POST", "/api/v1/me/avatar/uploads"),  # phase 5
    ("DELETE", "/api/v1/me/avatar"),  # phase 5
}
# Rows of API.md §6, §7 and §10 that phase 2 builds: the public catalogue reads.
PHASE_2_SECTIONS = ("6", "7", "10")
LATER_PHASES = re.compile(r"/me/|/nutrition/(meals|water|summary)")

# OpenAPI schema → where API.md lists its fields (the first `{…}` after this text).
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
    "AppConfig": "| `/v1/meta/app-config` | P | ",
    "Muscle": "\nMuscle ",
    "ExerciseCard": "\nExerciseCard ",
    "AnatomyModel": "\nAnatomyModel ",
    "Program": "\nProgram ",
    "Food": "\nFood ",
    "CatalogMeta": "| `/v1/meta/catalog` | → 200 `",
}


@pytest.fixture(scope="module")
def openapi(settings: Settings) -> dict[str, Any]:
    return create_app(settings).openapi()


def section(text: str, number: str) -> str:
    start = text.index(f"\n## {number}. ")
    return text[start : text.index("\n## ", start + 1)]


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
    """`{id, role: user|admin, …}` after `marker` in API.md → {"id": "", "role": "user|admin", …}."""
    start = API_MD.index(marker) + len(marker)
    body = API_MD[API_MD.index("{", start) + 1 : API_MD.index("}", start)]
    fields = {}
    for part in body.split(","):
        name, _, kind = part.partition(":")
        fields[name.split()[0]] = kind.strip()
    return fields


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


@pytest.mark.parametrize(("schema", "marker"), DOCUMENTED_OBJECTS.items(), ids=list(DOCUMENTED_OBJECTS))
def test_fields_match_api_md(openapi: dict[str, Any], schema: str, marker: str) -> None:
    properties = openapi["components"]["schemas"][schema]["properties"]
    documented = documented_fields(marker)

    assert set(properties) == set(documented)
    for name, kind in documented.items():
        if re.fullmatch(r"[a-z_]+(\|[a-z_]+)+", kind):  # an enum such as `plan: free|premium`
            assert enum_of(properties[name]) == set(kind.split("|")), name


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
