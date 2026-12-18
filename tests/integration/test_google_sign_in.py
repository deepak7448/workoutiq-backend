"""Continue with Google: log in, join an existing account, sign up, and confirm a deletion."""

from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest
from httpx import Response
from sqlalchemy import func, select, update

from app.clients.google_id import GoogleAccount
from app.models.auth import AuthIdentity, User, UserConsent
from app.services.google_sign_in import challenge_of
from tests.conftest import Api
from tests.helpers import PASSWORD, bearer, error_code, login, register, sign_up

pytestmark = pytest.mark.integration

EMAIL = "asha@gmail.com"
TOKEN = "google-code-asha"
VERIFIER = "test-only-verifier-0123456789-0123456789-01"
TERMS = {"adult_confirmed": True, "accepted": {"terms": "v1", "privacy_notice": "v1"}}


def knows(api: Api, token: str = TOKEN, email: str = EMAIL, subject: str = "g-1", owns: bool = True) -> None:
    api.google.accounts[token] = GoogleAccount(subject=subject, email=email, owns_email=owns)


async def browser(api: Api, google_answer: dict[str, str]) -> dict[str, str]:
    """The browser's part: our start page, Google's (the person chooses), our callback. What the app gets."""
    start = await api.client.get("/api/v1/auth/google/start", params={"challenge": challenge_of(VERIFIER)})
    assert start.status_code == 302, start.text
    page = urlsplit(start.headers["location"])
    if page.scheme != "https":
        return dict(parse_qsl(page.query))
    answer = dict(parse_qsl(page.query)) | google_answer
    back = await api.client.get("/api/v1/auth/google/callback", params=answer)
    assert back.status_code == 302, back.text
    assert back.headers["location"].startswith("com.workoutiq.app://google?")
    return dict(parse_qsl(urlsplit(back.headers["location"]).query))


async def proof(api: Api, token: str = TOKEN) -> dict[str, str]:
    return {"code": (await browser(api, {"code": token}))["code"], "verifier": VERIFIER}


async def post(api: Api, body: dict[str, Any]) -> Response:
    return await api.client.post("/api/v1/auth/google", json=body)


async def google(api: Api, token: str = TOKEN, terms: dict[str, Any] | None = None) -> Response:
    return await post(api, await proof(api, token) | ({"sign_up": terms} if terms else {}))


async def count(api: Api, model: type[User] | type[AuthIdentity] | type[UserConsent]) -> int:
    async with api.db() as session:
        return await session.scalar(select(func.count()).select_from(model)) or 0


async def test_someone_new_confirms_the_terms_before_anything_is_stored(api: Api) -> None:
    knows(api)

    asked = await google(api)

    assert (asked.status_code, error_code(asked)) == (422, "sign_up_needed")
    assert await count(api, User) == 0
    made = await google(api, terms=TERMS)
    assert made.status_code == 200, made.text
    me = made.json()["user"]
    assert (me["email"], me["email_verified"], me["has_password"]) == (EMAIL, True, False)
    assert await count(api, UserConsent) == 2
    again = await google(api)
    assert again.json()["user"]["id"] == me["id"], "from now on it just logs in"


async def test_under_18_makes_no_account(api: Api) -> None:
    knows(api)

    refused = await google(api, terms=TERMS | {"adult_confirmed": False})

    assert refused.status_code == 422
    assert await count(api, User) == 0


async def test_it_joins_the_account_with_the_same_email(api: Api) -> None:
    account = await sign_up(api, EMAIL)
    knows(api)

    signed_in = await google(api)

    assert signed_in.status_code == 200, signed_in.text
    assert signed_in.json()["user"]["id"] == account["user"]["id"]
    assert signed_in.json()["user"]["has_password"] is True
    assert (await login(api.client, EMAIL)).status_code == 200, "the password still works"


async def test_the_google_account_is_known_by_its_id_not_its_email(api: Api) -> None:
    account = await sign_up(api, EMAIL)
    knows(api)
    await google(api)
    knows(api, "renamed", email="asha.new@gmail.com")

    assert (await google(api, "renamed")).json()["user"]["id"] == account["user"]["id"]


@pytest.mark.parametrize("has_account", [True, False])
async def test_an_address_google_does_not_run_is_refused_the_same_with_and_without_an_account(
    api: Api, has_account: bool
) -> None:
    if has_account:
        await sign_up(api, "asha@example.com")
    knows(api, email="asha@example.com", owns=False)

    refused = await google(api, terms=TERMS)

    assert (refused.status_code, error_code(refused)) == (422, "google_email_unsupported")
    assert await count(api, AuthIdentity) == 0


async def test_it_finishes_an_unfinished_sign_up_and_kills_its_code(api: Api) -> None:
    await register(api, EMAIL)
    code = api.outbox.last_code(EMAIL)
    knows(api)

    assert (await google(api, terms=TERMS)).status_code == 200
    assert await count(api, User) == 1
    late = await api.client.post(
        "/api/v1/auth/verify-email", json={"email": EMAIL, "code": code, "password": PASSWORD} | TERMS
    )
    assert error_code(late) == "code_invalid"


async def test_a_suspended_or_closed_account_stays_shut(api: Api) -> None:
    await sign_up(api, EMAIL)
    knows(api)
    for status, code in (("suspended", "account_suspended"), ("deleted", "google_sign_in_failed")):
        async with api.db() as session:
            deleted_at = func.now() if status == "deleted" else None
            await session.execute(update(User).values(status=status, deleted_at=deleted_at))
            await session.commit()

        assert error_code(await google(api, terms=TERMS)) == code
    assert await count(api, AuthIdentity) == 0


async def test_the_code_lasts_through_the_terms_and_works_once(api: Api) -> None:
    knows(api)
    mine = await proof(api)

    assert error_code(await post(api, mine)) == "sign_up_needed"
    assert (await post(api, mine | {"sign_up": TERMS})).status_code == 200
    assert error_code(await post(api, mine)) == "google_sign_in_failed"


async def test_a_code_caught_by_another_app_is_worthless(api: Api) -> None:
    knows(api)
    mine = await proof(api)

    assert error_code(await post(api, mine | {"verifier": "x" * 43})) == "google_sign_in_failed"
    assert error_code(await post(api, mine)) == "google_sign_in_failed", "and it is used up"


async def test_the_app_hears_why_it_did_not_work(api: Api) -> None:
    knows(api)
    assert await browser(api, {"error": "access_denied"}) == {"error": "cancelled"}
    assert await browser(api, {"code": "forged"}) == {"error": "google_sign_in_failed"}
    assert await browser(api, {"code": TOKEN, "state": "guessed"}) == {"error": "google_sign_in_failed"}
    api.google.down = True
    assert await browser(api, {"code": TOKEN}) == {"error": "unavailable"}
    api.app.state.google_id = None
    assert await browser(api, {"code": TOKEN}) == {"error": "unavailable"}


async def test_a_callback_link_works_once(api: Api) -> None:
    knows(api)
    start = await api.client.get("/api/v1/auth/google/start", params={"challenge": challenge_of(VERIFIER)})
    link = {"state": dict(parse_qsl(urlsplit(start.headers["location"]).query))["state"], "code": TOKEN}

    first, second = [
        (await api.client.get("/api/v1/auth/google/callback", params=link)).headers["location"]
        for _ in range(2)
    ]
    assert "code=" in first
    assert second.endswith("error=google_sign_in_failed")


async def test_the_app_is_told_whether_google_login_is_on(api: Api) -> None:
    assert (await api.client.get("/api/v1/meta/app-config")).json()["google_login"] is True
    api.app.state.google_id = None
    assert (await api.client.get("/api/v1/meta/app-config")).json()["google_login"] is False


async def test_tries_are_limited_per_network(api: Api) -> None:
    made_up = {"code": "made-up", "verifier": VERIFIER}
    assert [(await post(api, made_up)).status_code for _ in range(21)] == [422] * 20 + [429]

    knows(api)
    answers = [await browser(api, {"code": TOKEN}) for _ in range(21)]
    assert all("code" in answer for answer in answers[:20])
    assert answers[20] == {"error": "rate_limited"}


async def delete(api: Api, headers: dict[str, str], **confirmation: Any) -> Response:
    body = confirmation | {"confirm": "DELETE"}
    return await api.client.request("DELETE", "/api/v1/me", headers=headers, json=body)


async def test_an_account_without_a_password_is_deleted_with_its_own_google_account(api: Api) -> None:
    knows(api)
    headers = bearer((await google(api, terms=TERMS)).json()["tokens"])
    knows(api, "ravi", email="ravi@gmail.com", subject="g-2")

    assert (await delete(api, headers)).status_code == 422, "no proof"
    assert error_code(await delete(api, headers, google=await proof(api, "ravi"))) == "google_other_account"
    assert (await delete(api, headers, google=await proof(api))).status_code == 202


async def test_google_does_not_replace_the_password_of_an_account_that_has_one(api: Api) -> None:
    await sign_up(api, EMAIL)
    knows(api)
    headers = bearer((await google(api)).json()["tokens"])

    assert (await delete(api, headers, google=await proof(api))).status_code == 422
    assert (await delete(api, headers, password=PASSWORD)).status_code == 202


async def test_a_reset_code_sets_the_first_password(api: Api) -> None:
    knows(api)
    await google(api, terms=TERMS)
    await api.client.post("/api/v1/auth/password/forgot", json={"email": EMAIL})
    code = api.outbox.last_code(EMAIL, "reset_password")

    body = {"email": EMAIL, "code": code, "new_password": PASSWORD}
    assert (await api.client.post("/api/v1/auth/password/reset", json=body)).status_code == 204

    signed_in = await login(api.client, EMAIL)
    assert signed_in.json()["user"]["has_password"] is True
    assert (await google(api)).status_code == 200, "and Google still works"


async def test_changing_the_email_unlinks_the_old_google_account(api: Api) -> None:
    await sign_up(api, EMAIL)
    knows(api)
    headers = bearer((await google(api)).json()["tokens"])
    new = "asha.new@example.com"
    body = {"new_email": new, "password": PASSWORD}
    await api.client.post("/api/v1/auth/email/change", headers=headers, json=body)
    confirm = {"new_email": new, "code": api.outbox.last_code(new, "change_email")}
    done = await api.client.post("/api/v1/auth/email/change/confirm", headers=headers, json=confirm)
    assert done.status_code == 204, done.text

    assert error_code(await google(api)) == "sign_up_needed"
