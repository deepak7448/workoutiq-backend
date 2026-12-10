"""Staff sign-in with cookies + CSRF, and RBAC (ARCHITECTURE §6.3, §6.4)."""

from http.cookies import SimpleCookie

import pytest
from fastapi import Depends
from httpx import Response

from app.api.deps import ACCESS_COOKIE, CSRF_COOKIE, REFRESH_COOKIE, require_perm
from app.services.users import UsersService
from tests.conftest import Api
from tests.fakes import MemoryStorage
from tests.helpers import PASSWORD, bearer, error_code, sign_up

pytestmark = pytest.mark.integration

STAFF_EMAIL = "staff@example.com"
ADMIN_LOGIN = "/api/v1/auth/admin/login"


async def make_staff(api: Api, role: str = "admin", email: str = STAFF_EMAIL) -> None:
    async with api.db() as db:
        await UsersService(db, MemoryStorage()).create_staff(email, PASSWORD, role, "Riya")  # type: ignore[arg-type]


def cookies_of(response: Response) -> dict[str, SimpleCookie]:
    jar = {}
    for header in response.headers.get_list("set-cookie"):
        cookie: SimpleCookie = SimpleCookie()
        cookie.load(header)
        jar[next(iter(cookie))] = cookie
    return jar


def cookie_header(response: Response) -> dict[str, str]:
    """httpx won't send `Secure` cookies to http://test, so tests send them by hand."""
    values = {name: cookie[name].value for name, cookie in cookies_of(response).items()}
    return {"Cookie": "; ".join(f"{name}={value}" for name, value in values.items())}


def csrf_of(response: Response) -> str:
    return cookies_of(response)[CSRF_COOKIE][CSRF_COOKIE].value


async def admin_login(api: Api, email: str = STAFF_EMAIL) -> Response:
    return await api.client.post(ADMIN_LOGIN, json={"email": email, "password": PASSWORD})


async def test_admin_login_sets_cookies_and_returns_session(api: Api) -> None:
    await make_staff(api)

    response = await admin_login(api)

    assert response.status_code == 200
    body = response.json()
    assert body["email"] == STAFF_EMAIL
    assert body["name"] == "Riya"
    assert body["role"] == "admin"
    jar = cookies_of(response)
    access = jar[ACCESS_COOKIE][ACCESS_COOKIE]
    refresh = jar[REFRESH_COOKIE][REFRESH_COOKIE]
    csrf = jar[CSRF_COOKIE][CSRF_COOKIE]
    assert access["httponly"]
    assert access["secure"]
    assert access["samesite"] == "strict"
    assert access["path"] == "/"
    assert refresh["httponly"]
    assert refresh["path"] == "/api/v1/auth"
    assert not csrf["httponly"]


async def test_cookie_session_reads_me(api: Api) -> None:
    await make_staff(api)
    signed_in = await admin_login(api)

    me = await api.client.get("/api/v1/me", headers=cookie_header(signed_in))

    assert me.status_code == 200
    assert me.json()["role"] == "admin"


async def test_cookie_write_needs_csrf_header(api: Api) -> None:
    await make_staff(api)
    signed_in = await admin_login(api)
    headers = cookie_header(signed_in)

    without = await api.client.patch("/api/v1/me/profile", headers=headers, json={"full_name": "R"})
    wrong = await api.client.patch(
        "/api/v1/me/profile", headers=headers | {"X-CSRF-Token": "nope"}, json={"full_name": "R"}
    )
    right = await api.client.patch(
        "/api/v1/me/profile", headers=headers | {"X-CSRF-Token": csrf_of(signed_in)}, json={"full_name": "R"}
    )

    assert without.status_code == wrong.status_code == 403
    assert error_code(without) == error_code(wrong) == "csrf_failed"
    assert right.status_code == 200


async def test_non_staff_admin_login_is_422(api: Api) -> None:
    await sign_up(api, "person@example.com")

    response = await admin_login(api, "person@example.com")

    assert response.status_code == 422
    assert error_code(response) == "not_staff"


async def test_admin_refresh_by_cookie(api: Api) -> None:
    await make_staff(api)
    signed_in = await admin_login(api)
    headers = cookie_header(signed_in)

    no_csrf = await api.client.post("/api/v1/auth/refresh", headers=headers)
    refreshed = await api.client.post(
        "/api/v1/auth/refresh", headers=headers | {"X-CSRF-Token": csrf_of(signed_in)}
    )

    assert no_csrf.status_code == 403
    assert refreshed.status_code == 204
    assert {ACCESS_COOKIE, REFRESH_COOKIE, CSRF_COOKIE} <= cookies_of(refreshed).keys()


async def test_admin_logout_clears_cookies(api: Api) -> None:
    await make_staff(api)
    signed_in = await admin_login(api)
    headers = cookie_header(signed_in) | {"X-CSRF-Token": csrf_of(signed_in)}

    out = await api.client.post("/api/v1/auth/logout", headers=headers)
    refresh = await api.client.post("/api/v1/auth/refresh", headers=headers)

    assert out.status_code == 204
    assert all(cookie[name]["max-age"] == "0" for name, cookie in cookies_of(out).items())
    assert refresh.status_code == 401


async def test_admin_password_change_sets_new_cookies(api: Api) -> None:
    await make_staff(api)
    signed_in = await admin_login(api)
    old = cookie_header(signed_in) | {"X-CSRF-Token": csrf_of(signed_in)}

    changed = await api.client.post(
        "/api/v1/auth/password/change",
        headers=old,
        json={"current_password": PASSWORD, "new_password": "brand-new-password-1"},
    )

    assert changed.status_code == 204
    assert {ACCESS_COOKIE, REFRESH_COOKIE, CSRF_COOKIE} <= cookies_of(changed).keys()
    assert (await api.client.get("/api/v1/me", headers=old)).status_code == 401
    assert (await api.client.get("/api/v1/me", headers=cookie_header(changed))).status_code == 200


@pytest.mark.parametrize(("role", "status"), [("admin", 200), ("support", 403), (None, 403)])
async def test_require_perm_follows_the_matrix(api: Api, role: str | None, status: int) -> None:
    async def probe() -> dict[str, bool]:
        return {"ok": True}

    api.app.add_api_route(
        "/api/v1/admin/probe", probe, dependencies=[Depends(require_perm("config", "edit"))]
    )
    if role:
        await make_staff(api, role)
        headers = cookie_header(await admin_login(api))
    else:
        headers = bearer((await sign_up(api, "person@example.com"))["tokens"])

    response = await api.client.get("/api/v1/admin/probe", headers=headers)

    assert response.status_code == status
    if status == 403:
        assert error_code(response) == "forbidden"
