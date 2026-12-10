"""One device at a time (user decision 2026-12-10, ARCHITECTURE §6.2): exactly one refresh-token row per user,
across the phone and the admin site; a new sign-in signs the other device out at once."""

import asyncio
import uuid
from collections.abc import Coroutine
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import time_machine
from httpx import Response
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import RefreshToken, User
from app.models.configuration import ConfigKey
from app.repositories import tokens as token_rows
from tests.conftest import Api
from tests.helpers import bearer, error_code, login, save_config, sign_up
from tests.integration.test_auth_admin import admin_login, make_staff

pytestmark = pytest.mark.integration

EMAIL = "asha@example.com"


async def refresh(api: Api, tokens: dict[str, Any]) -> Response:
    return await api.client.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})


async def me(api: Api, tokens: dict[str, Any]) -> Response:
    return await api.client.get("/api/v1/me", headers=bearer(tokens))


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
    the first one's family, even though the token row it found at the start was revoked."""
    tokens = (await sign_up(api, EMAIL))["tokens"]
    assert (await api.client.post("/api/v1/auth/logout", headers=bearer(tokens))).status_code == 204
    user_id = (await rows(api))[0].user_id
    now = datetime.now(UTC)

    def start(session: AsyncSession, family_id: uuid.UUID) -> Coroutine[Any, Any, uuid.UUID | None]:
        return token_rows.start(
            session,
            user_id=user_id,
            family_id=family_id,
            client="mobile",
            token_hash=family_id.bytes,
            expires_at=now + timedelta(days=30),
            now=now,
        )

    first_family = uuid.uuid4()
    async with api.db() as first, api.db() as second:
        await start(first, first_family)
        racing = asyncio.create_task(start(second, uuid.uuid4()))
        await asyncio.sleep(0.2)
        assert not racing.done()  # waiting for the first sign-in to finish
        await first.commit()
        assert await racing == first_family
        await second.commit()
