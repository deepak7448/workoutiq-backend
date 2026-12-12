"""Every admin route, for admin / content_editor / support / app user / anonymous, generated from
admin_demo.json `roles.matrix` (spec §30 "Permission tests"): allowed → neither 401 nor 403; else 403
(signed in) or 401 (anonymous). Every admin route declares a permission, the one API.md §19 lists."""

import json
import re
import uuid
from typing import Any

import pytest
from fastapi.routing import APIRoute

from app.core.config import Settings
from app.main import create_app
from tests.admin.helpers import staff
from tests.conftest import Api
from tests.contract.test_docs_drift import API_MD, section
from tests.helpers import signed_in
from tests.integration.test_route_permissions import api_routes, calls

pytestmark = pytest.mark.integration

STAFF_ROLES = ("admin", "content_editor", "support")


def permissions(routes: list[Any]) -> dict[tuple[str, str], tuple[str, str] | None]:
    """(method, path) → (area, action) of every route under /api/v1/admin; None where it has none."""
    found: dict[tuple[str, str], tuple[str, str] | None] = {}
    for route in api_routes(routes):
        assert isinstance(route, APIRoute)
        if not route.path.startswith("/api/v1/admin"):
            continue
        permission = next((c.permission for c in calls(route.dependant) if hasattr(c, "permission")), None)
        found |= {(method, route.path): permission for method in route.methods or ()}
    return found


def documented_permissions() -> dict[tuple[str, str], tuple[str, str]]:
    """API.md §19's table: every `METHOD `/v1/admin/…`` in a row, with that row's `area.action`."""
    found = {}
    for line in section(API_MD, "19").splitlines():
        cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
        perm = re.fullmatch(r"`(\w+)\.(\w+)`", cells[-1])
        if not perm:
            continue
        for method, path in re.findall(r"\b(GET|POST|PUT|PATCH|DELETE) `(/v1/admin/[^`?]+)[^`]*`", cells[1]):
            found[(method, f"/api{path}")] = (perm.group(1), perm.group(2))
    return found


def test_every_admin_route_has_the_permission_api_md_lists(settings: Settings) -> None:
    routes = permissions(create_app(settings).routes)

    assert {route for route, permission in routes.items() if permission is None} == set()
    assert routes == documented_permissions()


def admin_routes(api: Api) -> list[tuple[str, str, tuple[str, str]]]:
    """(method, url with sample path values, (area, action)) of every admin route."""
    found = []
    for (method, path), permission in permissions(api.app.routes).items():
        assert permission is not None
        # A uuid fits every path parameter type the admin uses (keys too: lower-case hex and dashes are
        # refused by the key pattern, which gives 422, still not 401/403).
        found.append((method, re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path), permission))
    return found


async def test_every_admin_route_follows_the_role_matrix(api: Api, settings: Settings) -> None:
    matrix: dict[str, dict[str, list[str]]] = json.loads(
        (settings.seed_data_dir / "admin_demo.json").read_text()
    )["roles"]["matrix"]
    headers: dict[str, dict[str, str]] = {role: await staff(api, role) for role in STAFF_ROLES}
    headers["user"] = await signed_in(api)
    headers["anonymous"] = {}
    routes = admin_routes(api)
    assert len(routes) > 40

    wrong: list[Any] = []
    for method, url, (area, action) in routes:
        for who, sent in headers.items():
            response = await api.client.request(method, url, headers=sent, json={})
            if who == "anonymous":
                ok = response.status_code == 401
            elif who in STAFF_ROLES and action in matrix[who][area]:
                ok = response.status_code not in (401, 403)
            else:
                ok = response.status_code == 403
            if not ok:
                wrong.append((who, method, url, response.status_code))
    assert not wrong
