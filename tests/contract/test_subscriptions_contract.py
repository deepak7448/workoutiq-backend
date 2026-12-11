"""Subscriptions (API.md §15, §20) against what the phone and the seed hold: the product keys and periods in
subscription.json (the phone's upgrade screen lists them), the exact Subscription and SubscriptionPlan shapes,
the error bodies of the new codes and their copy in copy_states.json (English and hi_IN), and the status codes
the stores expect from the webhooks. Also: the OpenAPI rules of §15, what in_app_purchase sends, verify
replays, the statuses the phone maps (§4.6), the token without `plan`, and strict xfails for phone and admin
gaps."""

import json
import re
import uuid
from datetime import UTC, datetime
from typing import Any, get_args

import jwt
import pytest

from app.clients.stores import Status
from app.core.config import Settings
from app.core.seed_files import read_seed_json
from app.schemas.subscriptions import SubscriptionStatus
from app.services import rate_limit
from tests.conftest import Api
from tests.contract.test_coach_contract import PHONE, PHONE_LOCALE
from tests.contract.test_error_bodies import assert_error
from tests.helpers import signed_in
from tests.integration.test_auth import suspend
from tests.integration.test_subscriptions import (
    APPLE_HOOK,
    GOOGLE_HOOK,
    MINE,
    RESTORE,
    TOKEN,
    VERIFY,
    google_push,
    premium_with_play,
    rows,
    store_says,
    verify_play,
)
from tests.integration.test_workouts import my_id

pytestmark = pytest.mark.contract

SUBSCRIPTION_KEYS = {"plan", "status", "store", "product_key", "started_at", "renews_on", "access_until"}
NEW_CODES = ["purchase_invalid", "purchase_linked_elsewhere", "store_unavailable"]
PLAY_VERIFY = {"store": "google_play", "product_key": "monthly", "purchase_token": TOKEN}
PLAY_RESTORE = {"store": "google_play", "purchase_tokens": [TOKEN]}
APPLE_JWS = "eyJhbGciOiJFUzI1NiIsIng1YyI6WyJ" + "A" * 7_000 + "." + "B" * 1_200 + "." + "C" * 86
ADMIN_DATA_TS = PHONE.parent / "workoutiq-admin" / "src" / "shared" / "types" / "data.ts"


def premium_prices(settings: Settings) -> list[dict[str, Any]]:
    plans = read_seed_json(settings.seed_data_dir, "subscription.json")["plans"]
    return next(p["prices"] for p in plans if p["id"] == "premium")


async def test_plans_offer_the_products_the_phone_shows(store_api: Api, settings: Settings) -> None:
    body = (await store_api.client.get("/api/v1/subscriptions/plans")).json()

    assert [plan["id"] for plan in body] == ["premium"]
    offered = {(p["key"], p["period"]) for p in body[0]["products"]}
    assert offered == {(p["id"], p["period"]) for p in premium_prices(settings)}
    for product in body[0]["products"]:
        assert set(product) == {"key", "period", "play_product_id", "app_store_product_id"}


async def test_subscription_has_exactly_the_documented_keys(store_api: Api) -> None:
    free = await signed_in(store_api, "free@example.com")
    premium = await premium_with_play(store_api)

    for headers in (free, premium):
        body = (await store_api.client.get(MINE, headers=headers)).json()
        assert set(body) == SUBSCRIPTION_KEYS
    verified = await verify_play(store_api, premium)
    assert set(verified.json()) == SUBSCRIPTION_KEYS


@pytest.mark.parametrize("code", NEW_CODES)
def test_every_new_error_code_has_copy_in_both_languages(settings: Settings, code: str) -> None:
    english = read_seed_json(settings.seed_data_dir, "copy_states.json")["errors"]
    hindi = read_seed_json(settings.seed_data_dir, "i18n/hi_IN/copy_states.json")["errors"]

    assert english[code]
    assert hindi[code]


async def test_purchase_errors_have_the_standard_body(store_api: Api) -> None:
    owner = await premium_with_play(store_api)
    other = await signed_in(store_api, "other@example.com")

    unknown = await verify_play(store_api, owner, token="never-bought")
    linked = await verify_play(store_api, other)
    store_api.play.down = True
    down = await verify_play(store_api, owner, token="token-while-down")

    assert_error(unknown, 422, "purchase_invalid")
    assert_error(linked, 409, "purchase_linked_elsewhere")
    assert_error(down, 503, "store_unavailable")
    assert int(down.headers["Retry-After"]) > 0


async def test_a_purchase_naming_another_account_is_409_in_the_standard_body(store_api: Api) -> None:
    """The phone puts the buyer's user id on the purchase (appAccountToken / obfuscatedExternalAccountId)."""
    headers = await signed_in(store_api)
    store_api.play.purchases[TOKEN] = store_says(account_id=str(uuid.uuid4()))
    store_api.play.purchases["mine"] = store_says(account_id=await my_id(store_api, headers))

    verified = await verify_play(store_api, headers)
    restored = await store_api.client.post(RESTORE, json=PLAY_RESTORE, headers=headers)
    own = await verify_play(store_api, headers, token="mine")

    for response in (verified, restored):
        error = assert_error(response, 409, "purchase_linked_elsewhere")
        assert (error["params"], error["fields"]) == ({}, {})
    assert own.status_code == 200


async def test_webhooks_answer_what_the_stores_expect(store_api: Api) -> None:
    await premium_with_play(store_api)
    store_api.play.purchases[TOKEN] = store_says("cancelled", auto_renews=False)

    google = await google_push(store_api, "m1", 3)
    forged_google = await google_push(store_api, "m2", 3, authorization="Bearer forged")
    forged_apple = await store_api.client.post(APPLE_HOOK, json={"signedPayload": "forged"})
    not_json = await store_api.client.post(GOOGLE_HOOK, content=b"x", headers={"Content-Type": "text/plain"})

    assert (google.status_code, google.content) == (204, b"")
    assert_error(forged_google, 401, "unauthenticated")
    assert_error(forged_apple, 401, "unauthenticated")
    assert not_json.status_code == 415  # the app-wide JSON-only rule, before any store check


async def test_an_address_past_60_refused_webhooks_gets_429_with_retry_after(store_api: Api) -> None:
    """Only refused calls get 429: a genuine Google push comes from Google's shared addresses, which anyone's
    Pub/Sub subscription can use, so it is never refused (fix round 2, security N1)."""
    await premium_with_play(store_api)
    for _forged in range(60):
        await store_api.client.post(APPLE_HOOK, json={"signedPayload": "forged"})

    forged_google = await google_push(store_api, "m1", 3, authorization="Bearer forged")
    forged_apple = await store_api.client.post(APPLE_HOOK, json={"signedPayload": "forged"})
    genuine_google = await google_push(store_api, "m2", 3)

    for blocked in (forged_google, forged_apple):
        error = assert_error(blocked, 429, "rate_limited")
        assert int(blocked.headers["Retry-After"]) == error["params"]["retry_after_s"] > 0
    assert genuine_google.status_code == 204


# --- OpenAPI against API.md §15 (field names are in test_docs_drift.py) ---


def test_openapi_has_the_section_15_rules(openapi: dict[str, Any]) -> None:
    paths, schemas = openapi["paths"], openapi["components"]["schemas"]
    verify_headers = {
        p["name"]: p["required"] for p in paths[VERIFY]["post"]["parameters"] if p["in"] == "header"
    }

    assert verify_headers["Idempotency-Key"] is True
    assert "204" in paths[GOOGLE_HOOK]["post"]["responses"]
    assert "200" in paths[APPLE_HOOK]["post"]["responses"]
    # The phone sends only the store's proof: every request body refuses unknown fields.
    for name in ("PurchaseProof", "RestoreRequest"):
        assert schemas[name]["additionalProperties"] is False, name
    for field in ("purchase_tokens", "signed_transactions"):
        kinds = schemas["RestoreRequest"]["properties"][field]["anyOf"]
        [proofs] = [kind for kind in kinds if "items" in kind]
        assert (proofs["minItems"], proofs["maxItems"]) == (1, 20), field  # API.md §15: 1-20
    restore_answer = paths[RESTORE]["post"]["responses"]["200"]["content"]["application/json"]["schema"]
    assert {"type": "null"} in restore_answer["anyOf"]  # "Subscription | null"


# --- what in_app_purchase sends ---


async def test_what_in_app_purchase_sends_is_accepted(store_api: Api) -> None:
    """Android: PurchaseDetails.verificationData.serverVerificationData is the Play purchase token (about 200
    characters). iOS with StoreKit 2: it is the transaction's jwsRepresentation, a JWS whose header carries a
    3-certificate x5c chain (about 8 KB)."""
    play_token = "kmnbjldndlhbalfbmjhnbnpf.AO-J1Oy" + "x" * 170
    jws = APPLE_JWS
    store_api.play.purchases[play_token] = store_says()
    store_api.app_store.transactions[jws] = "2000001"
    store_api.app_store.purchases["2000001"] = store_says(product="com.example.workoutiq.yearly")
    android = await signed_in(store_api, "android@example.com")
    iphone = await signed_in(store_api, "iphone@example.com")
    apple_body = {"store": "app_store", "product_key": "yearly", "signed_transaction": jws}

    play = await verify_play(store_api, android, token=play_token, key="android-1")
    apple = await store_api.client.post(
        VERIFY, json=apple_body, headers=iphone | {"Idempotency-Key": "ios-1"}
    )
    restored = await store_api.client.post(
        RESTORE, json={"store": "app_store", "signed_transactions": [jws]}, headers=iphone
    )

    assert (play.status_code, play.json()["plan"]) == (200, "premium")
    assert (apple.status_code, apple.json()["plan"]) == (200, "premium")
    assert restored.json() == apple.json()


@pytest.mark.parametrize(
    ("store", "proof", "other"),
    [
        ("google_play", "purchase_token", "signed_transaction"),
        ("app_store", "signed_transaction", "purchase_token"),
    ],
)
async def test_the_other_stores_proof_as_null_is_accepted(
    store_api: Api, store: str, proof: str, other: str
) -> None:
    """A Dart toJson writes every field, the unused one as null (json_serializable includeIfNull)."""
    store_api.play.purchases[TOKEN] = store_says()
    store_api.app_store.transactions[APPLE_JWS] = "2000001"
    store_api.app_store.purchases["2000001"] = store_says(product="com.example.workoutiq.monthly")
    headers = await signed_in(store_api)
    value = TOKEN if store == "google_play" else APPLE_JWS
    body = {"store": store, "product_key": "monthly", proof: value, other: None}

    response = await store_api.client.post(VERIFY, json=body, headers=headers | {"Idempotency-Key": "k"})

    assert (response.status_code, response.json()["plan"]) == (200, "premium")


async def test_the_stores_product_counts_not_the_one_the_phone_showed(store_api: Api) -> None:
    """A downgrade made in the store app: the phone showed yearly, the store sold monthly."""
    headers = await signed_in(store_api)
    store_api.play.purchases[TOKEN] = store_says(product="premium_monthly")

    response = await verify_play(store_api, headers, product_key="yearly")

    assert (response.status_code, response.json()["product_key"]) == (200, "monthly")


# --- idempotency (ARCHITECTURE §8) ---


async def test_a_replayed_verify_answers_the_same_and_stores_one_row(store_api: Api) -> None:
    headers = await signed_in(store_api)
    store_api.play.purchases[TOKEN] = store_says()

    first = await verify_play(store_api, headers, key="phone-key-1")
    replay = await verify_play(store_api, headers, key="phone-key-1")

    assert (first.status_code, replay.status_code) == (200, 200)
    assert replay.json() == first.json()
    assert len(await rows(store_api)) == 1


# --- statuses the phone maps (API.md §4.6) ---


async def test_signed_out_is_401(store_api: Api) -> None:
    for method, url, body in (
        ("GET", MINE, None),
        ("POST", VERIFY, PLAY_VERIFY),
        ("POST", RESTORE, PLAY_RESTORE),
    ):
        response = await store_api.client.request(method, url, json=body, headers={"Idempotency-Key": "k"})
        assert_error(response, 401, "unauthenticated")


async def test_a_suspended_account_is_403(store_api: Api) -> None:
    headers = await premium_with_play(store_api)
    await suspend(store_api, "asha@example.com")

    assert_error(await store_api.client.get(MINE, headers=headers), 403, "account_suspended")
    assert_error(await verify_play(store_api, headers, key="after-suspend"), 403, "account_suspended")
    assert_error(
        await store_api.client.post(RESTORE, json=PLAY_RESTORE, headers=headers), 403, "account_suspended"
    )


async def test_an_oversized_body_is_413(store_api: Api) -> None:
    headers = await signed_in(store_api)
    body = PLAY_VERIFY | {"purchase_token": "x" * 1_000_001}

    assert_error(
        await store_api.client.post(VERIFY, json=body, headers=headers | {"Idempotency-Key": "k"}),
        413,
        "payload_too_large",
    )


async def test_a_restore_past_the_purchase_checks_is_429_with_retry_after(store_api: Api) -> None:
    """verify and restore share 30 checks an hour per person; each distinct proof is one (API.md §15)."""
    headers = await signed_in(store_api)
    user_id = await my_id(store_api, headers)
    for _check in range(25):
        await rate_limit.retry_after(store_api.app.state.redis, f"purchases:{user_id}", 30, 3600)
    six_proofs = {"store": "google_play", "purchase_tokens": [f"t{n}" for n in range(6)]}

    response = await store_api.client.post(RESTORE, json=six_proofs, headers=headers)

    error = assert_error(response, 429, "rate_limited")
    assert int(response.headers["Retry-After"]) == error["params"]["retry_after_s"] > 0


@pytest.mark.parametrize(
    ("url", "body", "path", "key"),
    [
        pytest.param(
            VERIFY,
            {"store": "google_play", "product_key": "monthly"},
            "purchase_token",
            "field_required",
            id="no token",
        ),
        pytest.param(
            VERIFY, PLAY_VERIFY | {"purchase_token": ""}, "purchase_token", "too_short", id="empty token"
        ),
        pytest.param(VERIFY, PLAY_VERIFY | {"store": "huawei"}, "store", "field_invalid", id="unknown store"),
        pytest.param(
            VERIFY,
            {"store": "app_store", "product_key": "monthly", "purchase_token": TOKEN},
            "purchase_token",
            "field_invalid",
            id="the other store's proof",
        ),
        pytest.param(
            VERIFY,
            {"store": "app_store", "product_key": "monthly"},
            "signed_transaction",
            "field_required",
            id="no signed transaction",
        ),
        pytest.param(VERIFY, PLAY_VERIFY | {"plan": "premium"}, "plan", "field_invalid", id="a plan"),
        pytest.param(
            RESTORE,
            {"store": "app_store", "purchase_tokens": [TOKEN]},
            "purchase_tokens",
            "field_invalid",
            id="restore with the other store's proofs",
        ),
        pytest.param(
            RESTORE,
            {"store": "google_play", "purchase_tokens": ["t"] * 21},
            "purchase_tokens",
            "field_invalid",  # a list over its length is field_invalid {max}, as in the sync bodies
            id="21 tokens",
        ),
    ],
)
async def test_a_bad_body_is_422_naming_the_phone_field(
    store_api: Api, url: str, body: dict[str, Any], path: str, key: str
) -> None:
    headers = await signed_in(store_api)

    response = await store_api.client.post(url, json=body, headers=headers | {"Idempotency-Key": "k"})

    error = assert_error(response, 422, "validation_failed")
    assert error["fields"][path]["key"] == f"errors.{key}"


async def test_the_access_token_has_no_plan_and_me_follows_the_subscription(store_api: Api) -> None:
    headers = await premium_with_play(store_api)
    claims = jwt.decode(headers["Authorization"].removeprefix("Bearer "), options={"verify_signature": False})

    me = (await store_api.client.get("/api/v1/me", headers=headers)).json()

    assert "plan" not in claims
    assert me["plan"] == (await store_api.client.get(MINE, headers=headers)).json()["plan"] == "premium"


# --- phone gaps (flutter-engineer, content-curator) ---


@pytest.mark.xfail(
    strict=True,
    reason="DRIFT: the phone has no billing code: no in_app_purchase in pubspec.yaml and no call to "
    "/v1/subscriptions/*; Premium is the local demo flag UserService.plan (user_service.dart:35, set from "
    "demo.json or the sidebar). Add in_app_purchase, send serverVerificationData to verify/restore and read "
    "`plan` from GET /v1/subscriptions/me or /v1/me (flutter-engineer; ask the user before adding the "
    "package)",
)
def test_the_phone_buys_through_the_server() -> None:
    sources = "".join(file.read_text() for file in (PHONE / "lib").rglob("*.dart"))

    assert "in_app_purchase" in (PHONE / "pubspec.yaml").read_text()
    assert "/v1/subscriptions/verify" in sources
    assert "/v1/subscriptions/me" in sources


@pytest.mark.xfail(
    strict=True,
    reason="DRIFT: the phone's locales (assets/locales/en_US.json, 2026-12-10) have no states_errors_* keys, "
    "so a refused purchase can only show the generic error. Re-sync from fitzone-design and map each code "
    "(flutter-engineer)",
)
@pytest.mark.parametrize("code", NEW_CODES)
def test_the_phone_has_copy_for_each_purchase_error(code: str) -> None:
    assert f"states_errors_{code}" in PHONE_LOCALE


@pytest.mark.xfail(
    strict=True,
    reason="DRIFT: the phone's copy (assets/data/subscription.json and assets/locales/*.json, 2026-12-07/10) "
    "has only the demo status rows (free, premium_demo*), not the 7 store statuses fitzone-design added "
    "on 2026-12-11; re-sync with tool/sync_data.dart and regenerate the locales (flutter-engineer)",
)
@pytest.mark.parametrize("status", get_args(SubscriptionStatus))
def test_the_phone_has_copy_for_each_store_status(status: str) -> None:
    for locale in ("en_US", "hi_IN"):
        copy = json.loads((PHONE / "assets" / "locales" / f"{locale}.json").read_text())
        assert f"subscription_status_{status}" in copy, locale


@pytest.mark.parametrize("status", get_args(SubscriptionStatus))
def test_the_seed_has_copy_for_each_store_status(settings: Settings, status: str) -> None:
    for doc in ("subscription.json", "i18n/hi_IN/subscription.json"):
        assert status in read_seed_json(settings.seed_data_dir, doc)["status"], doc


async def test_started_at_is_the_stores_first_purchase_as_a_utc_instant(store_api: Api) -> None:
    headers = await premium_with_play(store_api)

    started_at = (await store_api.client.get(MINE, headers=headers)).json()["started_at"]

    assert datetime.fromisoformat(started_at) == store_api.play.purchases[TOKEN].started_at
    assert datetime.fromisoformat(started_at).tzinfo == UTC


@pytest.mark.parametrize("status", ["active", "in_grace", "cancelled"])
async def test_every_status_copy_with_a_date_gets_one(
    store_api: Api, settings: Settings, status: Status
) -> None:
    """status.{active,in_grace,cancelled} say "{date}": all three give access, so access_until is set."""
    assert "{date}" in read_seed_json(settings.seed_data_dir, "subscription.json")["status"][status]
    headers = await signed_in(store_api)
    store_api.play.purchases[TOKEN] = store_says(status)

    body = (await verify_play(store_api, headers)).json()

    assert (body["status"], body["plan"]) == (status, "premium")
    assert body["access_until"]


# --- admin (phase 9 serves GET /v1/admin/subscriptions; report only until then) ---


@pytest.mark.xfail(
    strict=True,
    reason="DRIFT: admin Subscriber.status is 'active' | 'cancelled' (workoutiq-admin data.ts:187) but the "
    "server has 7 statuses (API.md §20 Subscription); the subscribers table can't show in_grace, on_hold, "
    "expired, refunded or revoked (admin-web-engineer, before phase 9)",
)
def test_the_admin_knows_every_subscription_status() -> None:
    subscriber = re.search(r"interface Subscriber \{(.*?)\n\}", ADMIN_DATA_TS.read_text(), re.DOTALL)
    assert subscriber
    status = re.search(r"status: ([^;]+);", subscriber.group(1))
    assert status

    assert set(re.findall(r"'(\w+)'", status.group(1))) == set(get_args(SubscriptionStatus))
