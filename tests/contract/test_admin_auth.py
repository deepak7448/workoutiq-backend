"""The admin's `auth.signIn`, `auth.verify`, `auth.signOut` and the cookie refresh against the server
(workoutiq-admin src/shared/lib/api/types.ts `AdminApi.auth`, API.md §3, §19, ARCHITECTURE §6.3)."""

import re
from pathlib import Path
from typing import get_args

import pytest

from app.core.permissions import StaffRole
from tests.conftest import Api
from tests.helpers import sign_up
from tests.integration.test_auth_admin import admin_login, cookie_header, cookies_of, csrf_of, make_staff

pytestmark = pytest.mark.contract

ADMIN_TYPES = Path(__file__).resolve().parents[3] / "workoutiq-admin" / "src" / "shared" / "types"
SESSION_KEYS = {"user_id", "email", "name", "role", "expires_at"}  # API.md §3 `Session`
TOKENS_KEYS = {"access_token", "access_expires_in", "refresh_token", "token_type"}  # API.md §3 `Tokens`
SESSION_COOKIES = {"__Host-wiq_at", "wiq_rt", "__Host-wiq_csrf"}  # ARCHITECTURE §6.3


def ts_interface_fields(file: str, name: str) -> set[str]:
    source = (ADMIN_TYPES / file).read_text()
    body = re.search(rf"interface {name} \{{([^}}]*)\}}", source)
    assert body, f"{name} not found in {file}"
    return set(re.findall(r"(\w+)\??:", body.group(1)))


def ts_string_union(file: str, name: str) -> set[str]:
    source = (ADMIN_TYPES / file).read_text()
    union = re.search(rf"type {name} = ([^;]+);", source)
    assert union, f"{name} not found in {file}"
    return set(re.findall(r"'(\w+)'", union.group(1)))


@pytest.mark.parametrize("role", get_args(StaffRole))
async def test_sign_in_returns_the_session_for_every_staff_role(api: Api, role: str) -> None:
    await make_staff(api, role)

    response = await admin_login(api)

    assert response.status_code == 200
    session = response.json()
    assert set(session) == SESSION_KEYS
    assert session["role"] == role
    assert set(cookies_of(response)) == SESSION_COOKIES


def test_staff_roles_match_the_admin() -> None:
    assert ts_string_union("data.ts", "StaffRole") == set(get_args(StaffRole))


@pytest.mark.xfail(
    strict=True,
    reason="DRIFT: admin Session has `userId` (workoutiq-admin src/shared/types/admin.ts:57); "
    "API.md §3 and the server send `user_id` (admin-web-engineer)",
)
def test_admin_session_type_matches_the_server() -> None:
    assert ts_interface_fields("admin.ts", "Session") == SESSION_KEYS


async def test_verify_reads_me_with_the_cookie(api: Api) -> None:
    # auth.verify() is GET /v1/me (API.md §19); the admin builds its Session from these fields.
    await make_staff(api, "support")
    signed_in = await admin_login(api)

    me = await api.client.get("/api/v1/me", headers=cookie_header(signed_in))

    assert me.status_code == 200
    body = me.json()
    session = signed_in.json()
    assert (body["id"], body["email"], body["role"]) == (session["user_id"], session["email"], "support")
    assert body["profile"]["full_name"] == session["name"]
    assert body["status"] == "active"


async def test_cookie_refresh_is_204_with_new_cookies(api: Api) -> None:
    await make_staff(api)
    signed_in = await admin_login(api)
    headers = cookie_header(signed_in) | {"X-CSRF-Token": csrf_of(signed_in)}

    response = await api.client.post("/api/v1/auth/refresh", headers=headers)

    assert response.status_code == 204
    assert set(cookies_of(response)) == SESSION_COOKIES


async def test_sign_out_is_204_and_clears_the_cookies(api: Api) -> None:
    await make_staff(api)
    signed_in = await admin_login(api)
    headers = cookie_header(signed_in) | {"X-CSRF-Token": csrf_of(signed_in)}

    response = await api.client.post("/api/v1/auth/logout", headers=headers)

    assert response.status_code == 204
    cleared = cookies_of(response)
    assert set(cleared) == SESSION_COOKIES
    assert all(cookie[name]["max-age"] == "0" for name, cookie in cleared.items())


async def test_phone_refresh_returns_tokens(api: Api) -> None:
    refresh_token = (await sign_up(api, "asha@example.com"))["tokens"]["refresh_token"]

    response = await api.client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_token})

    assert response.status_code == 200
    tokens = response.json()
    assert set(tokens) == TOKENS_KEYS
    assert tokens["token_type"] == "Bearer"
    assert tokens["access_expires_in"] == 900
