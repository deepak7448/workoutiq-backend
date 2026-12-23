"""One device at a time (user decision 2026-12-10, ARCHITECTURE §6.2): exactly one refresh-token row per user,
across the phone and the admin site; a new sign-in signs the other device out at once."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest
import time_machine
from httpx import Response
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from structlog.testing import capture_logs

from app.api.deps import ACCESS_COOKIE, CSRF_COOKIE, REFRESH_COOKIE
from app.core.security import hash_password
from app.models.auth import RefreshToken, User
from app.models.configuration import ConfigKey
from app.repositories import tokens as token_rows
from app.services import auth as auth_service
from app.services.auth import revoked_key
from tests.conftest import Api
from tests.helpers import PASSWORD, bearer, error_code, login, save_config, sign_up
from tests.integration.test_auth_admin import admin_login, cookie_header, cookies_of, csrf_of, make_staff

pytestmark = pytest.mark.integration

EMAIL = "asha@example.com"


async def refresh(api: Api, tokens: dict[str, Any]) -> Response:
    return await api.client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})


async def me(api: Api, tokens: dict[str, Any]) -> Response:
    return await api.client.get("/api/v1/me", headers=bearer(tokens))


def admin_tokens(signed_in: Response) -> dict[str, str]:
    """The pair from the admin login's cookies, as the admin server keeps it."""
    jar = cookies_of(signed_in)
    return {
        "access_token": jar[ACCESS_COOKIE][ACCESS_COOKIE].value,
        "refresh_token": jar[REFRESH_COOKIE][REFRESH_COOKIE].value,
    }


def client_of(tokens: dict[str, Any]) -> str:
    claims = jwt.decode(tokens["access_token"], options={"verify_signature": False})
    return str(claims["cli"])


async def change_password(api: Api, headers: dict[str, str]) -> Response:
    body = {"current_password": PASSWORD, "new_password": "brand-new-password-1"}
    return await api.client.post("/api/v1/auth/password/change", headers=headers, json=body)


async def rows(api: Api, email: str = EMAIL) -> list[RefreshToken]:
    async with api.db() as db:
        user_id = await db.scalar(select(User.id).where(User.email == email))
        return list(await db.scalars(select(RefreshToken).where(RefreshToken.user_id == user_id)))


async def test_a_second_device_signs_the_first_out(api: Api) -> None:
    device_a = (await sign_up(api, EMAIL))["tokens"]
    device_b = (await login(api.client, EMAIL)).json()["tokens"]

    a_me = await me(api, device_a)
    a_refresh = await refresh(api, device_a)

    assert (a_me.status_code, error_code(a_me)) == (401, "session_replaced")  # at once, not in 15 min
    assert (a_refresh.status_code, error_code(a_refresh)) == (401, "session_replaced")
    assert (await me(api, device_b)).status_code == 200
    assert (await refresh(api, device_b)).status_code == 200
    assert len(await rows(api)) == 1


async def test_the_replaced_device_signing_out_leaves_the_new_one_alone(api: Api) -> None:
    device_a = (await sign_up(api, EMAIL))["tokens"]
    device_b = (await login(api.client, EMAIL)).json()["tokens"]

    with time_machine.travel(datetime.now(UTC) + timedelta(minutes=16)):  # A's access token has expired
        assert (await api.client.post("/api/v1/auth/logout", headers=bearer(device_a))).status_code == 204
        assert (await refresh(api, device_b)).status_code == 200


async def test_admin_and_phone_share_the_one_session(api: Api) -> None:
    await make_staff(api, "admin", EMAIL)
    phone = (await login(api.client, EMAIL)).json()["tokens"]

    assert (await admin_login(api, EMAIL)).status_code == 200
    phone_refresh = await refresh(api, phone)

    assert (phone_refresh.status_code, error_code(phone_refresh)) == (401, "session_replaced")
    assert len(await rows(api)) == 1
    assert (await rows(api))[0].client == "admin"


async def test_refreshing_keeps_one_row(api: Api) -> None:
    tokens = (await sign_up(api, EMAIL))["tokens"]
    for _ in range(3):
        response = await refresh(api, tokens)
        assert response.status_code == 200
        tokens = response.json()

    assert len(await rows(api)) == 1


async def test_refreshing_does_not_extend_the_sign_in(api: Api) -> None:
    tokens = (await sign_up(api, EMAIL))["tokens"]
    expires_at = (await rows(api))[0].expires_at

    with time_machine.travel(datetime.now(UTC) + timedelta(days=29)):
        tokens = (await refresh(api, tokens)).json()
    with time_machine.travel(expires_at + timedelta(seconds=1)):
        late = await refresh(api, tokens)

    assert (await rows(api))[0].expires_at == expires_at
    assert (late.status_code, error_code(late)) == (401, "token_expired")


async def test_a_phone_sign_in_lasts_30_days(api: Api) -> None:
    await sign_up(api, EMAIL)

    expires_at = (await rows(api))[0].expires_at

    assert abs(expires_at - (datetime.now(UTC) + timedelta(days=30))) < timedelta(minutes=1)


async def test_an_admin_sign_in_lasts_12_hours(api: Api) -> None:
    await make_staff(api, "admin", EMAIL)

    signed_in = await admin_login(api, EMAIL)

    expires_at = (await rows(api))[0].expires_at
    assert abs(expires_at - (datetime.now(UTC) + timedelta(hours=12))) < timedelta(minutes=1)
    max_age = int(cookies_of(signed_in)[REFRESH_COOKIE][REFRESH_COOKIE]["max-age"])
    assert 12 * 3600 - 5 <= max_age <= 12 * 3600


async def test_an_admin_refreshing_by_body_keeps_its_client_and_12_hours(api: Api) -> None:
    """The admin server sends the refresh token in the body, like the phone (sign-in review T1)."""
    await make_staff(api, "admin", EMAIL)
    tokens = admin_tokens(await admin_login(api, EMAIL))
    row = (await rows(api))[0]
    signed_in_at, expires_at = row.created_at, row.expires_at

    # Busy all day: a refresh every 40 minutes, inside the idle limit, up to the 12 h end.
    for minutes in range(40, 12 * 60, 40):
        with time_machine.travel(signed_in_at + timedelta(minutes=minutes)):
            response = await refresh(api, tokens)
        assert response.status_code == 200
        tokens = response.json()
        assert client_of(tokens) == "admin"
    with time_machine.travel(expires_at + timedelta(seconds=1)):
        late = await refresh(api, tokens)

    assert (await rows(api))[0].expires_at == expires_at
    assert (late.status_code, error_code(late)) == (401, "token_expired")


async def test_an_admin_sign_in_ends_after_45_idle_minutes(api: Api) -> None:
    await make_staff(api, "admin", EMAIL)
    tokens = admin_tokens(await admin_login(api, EMAIL))

    used = (await rows(api))[0].last_used_at
    with time_machine.travel(used + timedelta(minutes=45, seconds=-1)):
        in_time = await refresh(api, tokens)
    assert in_time.status_code == 200
    tokens = in_time.json()
    used = (await rows(api))[0].last_used_at  # each refresh counts as use
    with time_machine.travel(used + timedelta(minutes=45, seconds=1)), capture_logs() as logs:
        idle = await refresh(api, tokens)
        retry = await refresh(api, tokens)

    assert (idle.status_code, error_code(idle)) == (401, "token_expired")
    assert (retry.status_code, error_code(retry)) == (401, "unauthenticated")  # ended, not just refused
    row = (await rows(api))[0]
    assert row.revoked_at is not None
    assert await api.app.state.redis.exists(revoked_key(row.family_id))  # its access tokens stop now
    assert [line["reason"] for line in logs if line["event"] == "sign_in_ended"] == ["idle"]


async def test_an_idle_admin_refreshing_by_cookie_gets_no_new_cookies(api: Api) -> None:
    """Security review T5: the cookie route ends an idle sign-in the same way."""
    await make_staff(api, "admin", EMAIL)
    signed_in = await admin_login(api, EMAIL)
    used = (await rows(api))[0].last_used_at

    with time_machine.travel(used + timedelta(minutes=45, seconds=1)):
        idle = await api.client.post(
            "/api/v1/auth/refresh", headers=cookie_header(signed_in) | {"X-CSRF-Token": csrf_of(signed_in)}
        )

    assert (idle.status_code, error_code(idle)) == (401, "token_expired")
    assert "set-cookie" not in idle.headers
    assert (await rows(api))[0].revoked_at is not None


async def test_the_idle_limit_is_for_staff_only(api: Api) -> None:
    tokens = (await sign_up(api, EMAIL))["tokens"]

    with time_machine.travel(datetime.now(UTC) + timedelta(days=3)):
        response = await refresh(api, tokens)

    assert response.status_code == 200
    assert client_of(response.json()) == "mobile"


async def test_an_admin_password_change_by_bearer_stays_admin_with_its_end(api: Api) -> None:
    """Sign-in review R2: the client comes from the sign-in, not from how the token is sent."""
    await make_staff(api, "admin", EMAIL)
    tokens = admin_tokens(await admin_login(api, EMAIL))
    expires_at = (await rows(api))[0].expires_at

    with time_machine.travel(datetime.now(UTC) + timedelta(minutes=10)):
        changed = await change_password(api, bearer(tokens))

    assert changed.status_code == 200
    assert client_of(changed.json()) == "admin"
    row = (await rows(api))[0]
    assert (row.client, row.expires_at) == ("admin", expires_at)


async def test_a_phone_password_change_by_cookie_stays_mobile(api: Api) -> None:
    await make_staff(api, "admin", EMAIL)  # staff, but signed in on the phone
    phone = (await login(api.client, EMAIL)).json()["tokens"]
    csrf = "csrf-chosen-by-the-caller"
    cookies = f"{ACCESS_COOKIE}={phone['access_token']}; {CSRF_COOKIE}={csrf}"

    changed = await change_password(api, {"Cookie": cookies, "X-CSRF-Token": csrf})

    assert changed.status_code == 204
    new_access = cookies_of(changed)[ACCESS_COOKIE][ACCESS_COOKIE].value
    assert client_of({"access_token": new_access}) == "mobile"
    assert (await rows(api))[0].client == "mobile"


async def password_hash(api: Api) -> str | None:
    async with api.db() as db:
        return await db.scalar(select(User.password_hash).where(User.email == EMAIL))


async def update_row(api: Api, **values: Any) -> None:
    """Changes the sign-in in the database only, as when the Redis block of its access tokens failed."""
    async with api.db() as db:
        await db.execute(update(RefreshToken).values(**values))
        await db.commit()


async def signed_in_on(api: Api, client: str) -> dict[str, str]:
    await make_staff(api, "admin", EMAIL)
    if client == "admin":
        return admin_tokens(await admin_login(api, EMAIL))
    return dict((await login(api.client, EMAIL)).json()["tokens"])


def ended(minutes_idle: int) -> dict[str, Any]:
    now = datetime.now(UTC)
    return {
        "signed out": {"revoked_at": now},
        "past its end": {"expires_at": now - timedelta(seconds=1)},
        "idle": {"last_used_at": now - timedelta(minutes=minutes_idle)},
    }


@pytest.mark.parametrize("client", ["admin", "mobile"])
@pytest.mark.parametrize("how", ["signed out", "past its end", "idle"])
async def test_a_password_change_cannot_restart_an_ended_sign_in(api: Api, client: str, how: str) -> None:
    """An access token outlives its sign-in (Redis block failed, or up to 15 min): it can't revive it."""
    tokens = await signed_in_on(api, client)
    before = await password_hash(api)
    await update_row(api, **ended(minutes_idle=46)[how])

    changed = await change_password(api, bearer(tokens))

    if client == "mobile" and how == "idle":  # the idle limit is for staff only
        assert changed.status_code == 200
        return
    assert (changed.status_code, error_code(changed)) == (401, "unauthenticated")
    assert await password_hash(api) == before
    row = (await rows(api))[0]
    assert (row.revoked_at is not None) == (how == "signed out")


@pytest.mark.parametrize("action", ["refresh", "password change"])
async def test_an_admin_used_exactly_45_minutes_ago_is_still_signed_in(api: Api, action: str) -> None:
    """The limit is "more than 45 minutes" (review N3), for refresh and password change alike."""
    tokens = await signed_in_on(api, "admin")
    now = datetime.now(UTC) + timedelta(minutes=1)  # the access token is still valid
    await update_row(api, last_used_at=now - timedelta(minutes=45))

    with time_machine.travel(now, tick=False):
        if action == "refresh":
            response = await refresh(api, tokens)
        else:
            response = await change_password(api, bearer(tokens))

    assert response.status_code == 200


async def test_a_password_change_cannot_replace_a_newer_sign_in(api: Api) -> None:
    admin = await signed_in_on(api, "admin")
    admin_family = (await rows(api))[0].family_id
    phone = (await login(api.client, EMAIL)).json()["tokens"]
    phone_family = (await rows(api))[0].family_id
    await api.app.state.redis.delete(revoked_key(admin_family))  # as if the block had failed
    before = await password_hash(api)

    changed = await change_password(api, bearer(admin))

    assert (changed.status_code, error_code(changed)) == (401, "unauthenticated")
    assert await password_hash(api) == before
    assert (await rows(api))[0].family_id == phone_family
    assert (await me(api, phone)).status_code == 200


@pytest.mark.parametrize("client", ["admin", "mobile"])
async def test_a_sign_out_during_a_password_change_wins(
    api: Api, client: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sign-out lands while the slow password hash runs (reviews S1/S2): the change must not revive it."""
    tokens = await signed_in_on(api, client)
    before = await password_hash(api)
    hashing, release = asyncio.Event(), asyncio.Event()

    async def slow_hash(password: str) -> str:
        hashing.set()
        await release.wait()
        return await hash_password(password)

    monkeypatch.setattr(auth_service, "hash_password", slow_hash)
    changing = asyncio.create_task(change_password(api, bearer(tokens)))
    await hashing.wait()
    signed_out = await api.client.post("/api/v1/auth/logout", headers=bearer(tokens))
    release.set()
    changed = await changing

    assert signed_out.status_code == 204
    assert (changed.status_code, error_code(changed)) == (401, "unauthenticated")
    assert await password_hash(api) == before
    assert (await rows(api))[0].revoked_at is not None


async def test_the_last_tokens_before_the_12_h_end_end_with_it(api: Api) -> None:
    """Security review S3 and N4: the access token and the cookies stop at the sign-in's end."""
    await make_staff(api, "admin", EMAIL)
    signed_in = await admin_login(api, EMAIL)
    expires_at = (await rows(api))[0].expires_at
    await update_row(api, last_used_at=expires_at - timedelta(minutes=1))  # busy, not idle

    with time_machine.travel(expires_at - timedelta(seconds=30), tick=False):
        refreshed = await api.client.post(
            "/api/v1/auth/refresh", headers=cookie_header(signed_in) | {"X-CSRF-Token": csrf_of(signed_in)}
        )
    jar = cookies_of(refreshed)
    access = jar[ACCESS_COOKIE][ACCESS_COOKIE]
    with time_machine.travel(expires_at + timedelta(seconds=1)):
        late = await me(api, {"access_token": access.value})

    assert refreshed.status_code == 204
    assert all(jar[name][name]["max-age"] == "30" for name in (ACCESS_COOKIE, REFRESH_COOKIE, CSRF_COOKIE))
    assert (late.status_code, error_code(late)) == (401, "token_expired")


async def test_a_phone_token_by_cookie_gets_cookies_for_its_30_days(api: Api) -> None:
    """Review N4: cookies follow the sign-in's real end, whichever client it is."""
    phone = (await sign_up(api, EMAIL))["tokens"]
    cookies = f"{REFRESH_COOKIE}={phone['refresh_token']}; {CSRF_COOKIE}=chosen"
    refreshed = await api.client.post(
        "/api/v1/auth/refresh", headers={"Cookie": cookies, "X-CSRF-Token": "chosen"}
    )

    max_age = int(cookies_of(refreshed)[REFRESH_COOKIE][REFRESH_COOKIE]["max-age"])
    assert 30 * 86400 - 60 <= max_age <= 30 * 86400


async def test_a_sign_in_ending_is_logged_with_a_hashed_user_only(api: Api) -> None:
    """Security review S4: replaced and reused (theft) ends leave a line to alert on; no email or token."""
    with capture_logs() as logs:
        signed_up = await sign_up(api, EMAIL)
        old = (await login(api.client, EMAIL)).json()["tokens"]  # replaces the sign-up's sign-in
        assert (await refresh(api, old)).status_code == 200
        with time_machine.travel(datetime.now(UTC) + timedelta(seconds=16)):
            assert (await refresh(api, old)).status_code == 401

    ended = [line for line in logs if line["event"] == "sign_in_ended"]
    assert [line["reason"] for line in ended] == ["replaced", "reused"]
    assert all(set(line) == {"event", "log_level", "reason", "user"} for line in ended)
    assert signed_up["user"]["id"] not in str(ended)


async def test_parallel_refreshes_with_one_token_both_work(api: Api) -> None:
    tokens = (await sign_up(api, EMAIL))["tokens"]

    first, second = await asyncio.gather(refresh(api, tokens), refresh(api, tokens))

    assert (first.status_code, second.status_code) == (200, 200)
    # Either new refresh token works, whichever the app keeps; the sign-in isn't revoked.
    assert (await refresh(api, second.json())).status_code == 200
    assert (await refresh(api, first.json())).status_code == 200
    assert (await rows(api))[0].revoked_at is None


async def test_the_grace_window_cannot_be_stretched(api: Api) -> None:
    tokens = (await sign_up(api, EMAIL))["tokens"]
    start = datetime.now(UTC)
    assert (await refresh(api, tokens)).status_code == 200

    with time_machine.travel(start + timedelta(seconds=10)):
        assert (await refresh(api, tokens)).status_code == 200  # within 15 s: benign
    with time_machine.travel(start + timedelta(seconds=16)):
        again = await refresh(api, tokens)  # 16 s after the rotation, though only 6 s after the retry

    assert (again.status_code, error_code(again)) == (401, "token_reused")


async def test_an_old_token_after_the_window_ends_the_sign_in(api: Api) -> None:
    old = (await sign_up(api, EMAIL))["tokens"]
    new = (await refresh(api, old)).json()

    with time_machine.travel(datetime.now(UTC) + timedelta(seconds=16)):
        reused = await refresh(api, old)
        assert (reused.status_code, error_code(reused)) == (401, "token_reused")
        assert (await refresh(api, new)).status_code == 401
        assert (await me(api, new)).status_code == 401
    assert (await rows(api))[0].revoked_at is not None


async def test_logout_ends_refresh_even_within_the_window(api: Api) -> None:
    tokens = (await sign_up(api, EMAIL))["tokens"]
    new = (await refresh(api, tokens)).json()
    assert (await api.client.post("/api/v1/auth/logout", headers=bearer(new))).status_code == 204

    old_retry = await refresh(api, tokens)
    new_retry = await refresh(api, new)

    assert (old_retry.status_code, error_code(old_retry)) == (401, "unauthenticated")
    assert (new_retry.status_code, error_code(new_retry)) == (401, "unauthenticated")
    assert (await me(api, new)).status_code == 401


async def test_two_sign_ins_at_once_leave_one_live_family(api: Api) -> None:
    await sign_up(api, EMAIL)

    results = await asyncio.gather(login(api.client, EMAIL), login(api.client, EMAIL))

    pairs = [result.json()["tokens"] for result in results]
    working = [(await refresh(api, pair)).status_code == 200 for pair in pairs]
    assert sorted(working) == [False, True]  # the last one wins
    stored = await rows(api)
    assert len(stored) == 1
    assert stored[0].revoked_at is None


async def test_sign_ins_after_a_logout_still_replace_each_other(api: Api) -> None:
    """No live row to lock after a logout: the users row serialises the two sign-ins instead."""
    tokens = (await sign_up(api, EMAIL))["tokens"]
    assert (await api.client.post("/api/v1/auth/logout", headers=bearer(tokens))).status_code == 204

    results = await asyncio.gather(login(api.client, EMAIL), login(api.client, EMAIL))

    statuses = sorted([(await me(api, result.json()["tokens"])).status_code for result in results])
    assert statuses == [200, 401]


def new_sign_in_emails(api: Api) -> list[dict[str, str]]:
    return [message.params for message in api.outbox.sent if message.template == "new_sign_in"]


async def test_the_owner_is_emailed_only_when_a_live_session_was_replaced(api: Api) -> None:
    tokens = (await sign_up(api, EMAIL))["tokens"]
    assert (await api.client.post("/api/v1/auth/logout", headers=bearer(tokens))).status_code == 204
    await login(api.client, EMAIL)  # nothing live to replace
    assert new_sign_in_emails(api) == []

    await login(api.client, EMAIL)  # replaces the live sign-in

    [params] = new_sign_in_emails(api)
    assert set(params) == {"client_name", "signed_in_at"}  # when and where, no IP or location
    assert params["client_name"] == "the app"  # `client_names`, default from admin_demo.json


async def test_saved_client_names_override_the_default(api: Api) -> None:
    await save_config(api, ConfigKey.CLIENT_NAMES, {"mobile": "the workoutIQ app", "admin": "the admin site"})
    await sign_up(api, EMAIL)

    await login(api.client, EMAIL)

    [params] = new_sign_in_emails(api)
    assert params["client_name"] == "the workoutIQ app"


@pytest.mark.parametrize(
    "saved",
    [
        {"mobile": "the app\r\nBcc: someone@example.com", "admin": "the admin site"},
        {"mobile": "the app"},  # a key missing
        {"mobile": "the app", "admin": "the admin site", "watch": "the watch"},  # an extra key
        {"mobile": "x" * 41, "admin": "the admin site"},
        {"mobile": "", "admin": "the admin site"},
        "the app",
    ],
    ids=["CR/LF", "missing key", "extra key", "over 40", "empty", "not an object"],
)
async def test_invalid_saved_client_names_fall_back_to_the_default_unlogged(
    api: Api, saved: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    await save_config(api, ConfigKey.CLIENT_NAMES, saved)
    await sign_up(api, EMAIL)

    await login(api.client, EMAIL)

    [params] = new_sign_in_emails(api)
    assert params["client_name"] == "the app"
    logged = capsys.readouterr().out
    assert '"event": "configuration_invalid"' in logged
    assert "Bcc" not in logged
    assert "x" * 41 not in logged


async def test_a_redis_outage_while_blocking_does_not_fail_the_sign_in(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    await sign_up(api, EMAIL)

    def redis_down(family_id: object) -> str:
        raise RedisConnectionError("down")

    monkeypatch.setattr("app.services.auth.revoked_key", redis_down)
    response = await login(api.client, EMAIL)

    assert response.status_code == 200
    assert len(await rows(api)) == 1


async def test_a_sign_in_waits_for_one_in_progress_and_replaces_it(api: Api) -> None:
    """The race above, made deterministic: the second sign-in must wait on the users-row lock and then see
    the first one's family, even though the token row was revoked when it started."""
    tokens = (await sign_up(api, EMAIL))["tokens"]
    assert (await api.client.post("/api/v1/auth/logout", headers=bearer(tokens))).status_code == 204
    user_id = (await rows(api))[0].user_id
    now = datetime.now(UTC)

    async def start(session: AsyncSession, family_id: uuid.UUID) -> uuid.UUID | None:
        """Returns the family the locked row held."""
        old = await token_rows.lock(session, user_id)
        await token_rows.start(
            session,
            user_id=user_id,
            family_id=family_id,
            client="mobile",
            token_hash=family_id.bytes,
            expires_at=now + timedelta(days=30),
            now=now,
        )
        return old.family_id if old else None

    first_family = uuid.uuid4()
    async with api.db() as first, api.db() as second:
        await start(first, first_family)
        racing = asyncio.create_task(start(second, uuid.uuid4()))
        await asyncio.sleep(0.2)
        assert not racing.done()  # waiting for the first sign-in to finish
        await first.commit()
        assert await racing == first_family
        await second.commit()
