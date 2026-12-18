"""Changing the sign-in email: the password, then a code sent to the new address (user request 2026-12-18)."""

import pytest
from httpx import Response
from sqlalchemy import func, select

from app.models.auth import User
from tests.conftest import Api
from tests.helpers import PASSWORD, bearer, error_code, login, register, sign_up

pytestmark = pytest.mark.integration

OLD, NEW, OTHER = "asha@example.com", "asha.new@example.com", "other@example.com"


async def ask(api: Api, headers: dict[str, str], email: str = NEW, password: str = PASSWORD) -> Response:
    body = {"new_email": email, "password": password}
    return await api.client.post("/api/v1/auth/email/change", headers=headers, json=body)


async def confirm(api: Api, headers: dict[str, str], code: str, email: str = NEW) -> Response:
    body = {"new_email": email, "code": code}
    return await api.client.post("/api/v1/auth/email/change/confirm", headers=headers, json=body)


async def signed_in(api: Api, email: str = OLD) -> dict[str, str]:
    return bearer((await sign_up(api, email))["tokens"])


async def my_email(api: Api, headers: dict[str, str]) -> str:
    email: str = (await api.client.get("/api/v1/me", headers=headers)).json()["email"]
    return email


async def test_the_code_moves_the_account_to_the_new_email(api: Api) -> None:
    headers = await signed_in(api)

    asked = await ask(api, headers, "Asha.New@Example.com")

    assert asked.status_code == 202
    assert asked.json() == {"verification": "sent"}
    assert await my_email(api, headers) == OLD, "nothing changes before the code"
    changed = await confirm(api, headers, api.outbox.last_code(NEW, "change_email"))
    assert changed.status_code == 204, changed.text
    assert await my_email(api, headers) == NEW, "and this device stays signed in"
    notice = api.outbox.sent[-1]
    assert (notice.to, notice.template) == (OLD, "email_changed")
    assert NEW not in str(notice.params)
    assert (await login(api.client, OLD)).status_code == 401
    assert (await login(api.client, NEW)).status_code == 200


async def test_a_wrong_password_sends_nothing(api: Api) -> None:
    headers = await signed_in(api)
    sent = len(api.outbox.sent)

    response = await ask(api, headers, password="not-my-password")

    assert response.status_code == 422
    assert response.json()["error"]["fields"]["password"]["key"] == "errors.password_wrong"
    assert len(api.outbox.sent) == sent


async def test_the_email_it_already_has_is_refused(api: Api) -> None:
    response = await ask(api, await signed_in(api), OLD.upper())

    assert response.status_code == 422
    assert response.json()["error"]["fields"]["new_email"]["key"] == "errors.already_used"


async def test_another_accounts_email_gets_the_same_answer_and_its_owner_a_notice(api: Api) -> None:
    await sign_up(api, OTHER)
    headers = await signed_in(api)

    response = await ask(api, headers, OTHER)

    assert response.status_code == 202
    assert response.json() == {"verification": "sent"}
    assert (api.outbox.sent[-1].to, api.outbox.sent[-1].template) == (OTHER, "account_exists")
    refused = await confirm(api, headers, "123456", OTHER)
    assert (refused.status_code, error_code(refused)) == (422, "code_invalid")


async def test_an_email_taken_after_the_code_was_sent_is_refused(api: Api) -> None:
    headers = await signed_in(api)
    await ask(api, headers)
    code = api.outbox.last_code(NEW, "change_email")
    await sign_up(api, NEW)

    refused = await confirm(api, headers, code)

    assert (refused.status_code, error_code(refused)) == (422, "code_invalid")
    assert await my_email(api, headers) == OLD


async def test_an_unfinished_sign_up_with_the_email_gives_way(api: Api) -> None:
    await register(api, NEW)
    headers = await signed_in(api)
    await ask(api, headers)

    changed = await confirm(api, headers, api.outbox.last_code(NEW, "change_email"))

    assert changed.status_code == 204
    async with api.app.state.sessionmaker() as session:
        assert await session.scalar(select(func.count()).select_from(User).where(User.email == NEW)) == 1


async def test_the_code_works_only_for_the_email_it_was_sent_to(api: Api) -> None:
    headers = await signed_in(api)
    await ask(api, headers)
    code = api.outbox.last_code(NEW, "change_email")

    refused = await confirm(api, headers, code, "not.mine@example.com")

    assert (refused.status_code, error_code(refused)) == (422, "code_invalid")
    assert await my_email(api, headers) == OLD


async def test_another_persons_code_is_refused(api: Api) -> None:
    headers = await signed_in(api)
    await ask(api, headers)
    code = api.outbox.last_code(NEW, "change_email")

    refused = await confirm(api, await signed_in(api, OTHER), code)

    assert (refused.status_code, error_code(refused)) == (422, "code_invalid")


async def test_a_code_works_once(api: Api) -> None:
    headers = await signed_in(api)
    await ask(api, headers)
    code = api.outbox.last_code(NEW, "change_email")
    assert (await confirm(api, headers, code)).status_code == 204

    assert error_code(await confirm(api, headers, code)) == "code_invalid"


async def test_a_reset_code_sent_to_the_old_email_stops_working(api: Api) -> None:
    headers = await signed_in(api)
    await api.client.post("/api/v1/auth/password/forgot", json={"email": OLD})
    reset_code = api.outbox.last_code(OLD, "reset_password")
    await ask(api, headers)
    await confirm(api, headers, api.outbox.last_code(NEW, "change_email"))

    body = {"email": NEW, "code": reset_code, "new_password": "brand-new-password-1"}
    response = await api.client.post("/api/v1/auth/password/reset", json=body)

    assert (response.status_code, error_code(response)) == (422, "code_invalid")


async def test_it_needs_a_sign_in(api: Api) -> None:
    assert (await ask(api, {})).status_code == 401
    assert (await confirm(api, {}, "123456")).status_code == 401
