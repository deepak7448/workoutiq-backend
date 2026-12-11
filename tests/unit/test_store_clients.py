"""The real store clients (app/clients/play_billing.py, app_store.py) against test-made signatures and
stubbed store APIs: what they accept, what they refuse as forged, and how they read the stores' answers.
No network."""

import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import jwt
import pytest
from appstoreserverlibrary.api_client import APIException
from appstoreserverlibrary.models.Environment import Environment as AppleEnvironment
from appstoreserverlibrary.models.LastTransactionsItem import LastTransactionsItem
from appstoreserverlibrary.models.StatusResponse import StatusResponse
from appstoreserverlibrary.models.SubscriptionGroupIdentifierItem import SubscriptionGroupIdentifierItem
from appstoreserverlibrary.signed_data_verifier import SignedDataVerifier
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from app.clients.app_store import AppleAppStore
from app.clients.play_billing import GooglePlayBilling, purchase_from
from app.clients.stores import Environment, NotificationRefused, StoreUnavailable
from tests.store_signing import AppleTestChain, google_key, google_oidc_token

pytestmark = pytest.mark.unit

BUNDLE = "com.example.workoutiq"
ORIGINAL_ID = "2000001"
NOW_MS = int(time.time() * 1000)
DAY_MS = 86_400_000


# --- App Store ---


@pytest.fixture(scope="module")
def chain() -> AppleTestChain:
    return AppleTestChain()


def transaction(environment: str = "Sandbox", **changes: Any) -> dict[str, Any]:
    return {
        "appAccountToken": "7f6c8a5e-2a0e-4d55-9f1e-2c9f8b1d3e4a",
        "originalTransactionId": ORIGINAL_ID,
        "transactionId": "2000009",
        "productId": "com.example.workoutiq.monthly",
        "bundleId": BUNDLE,
        "type": "Auto-Renewable Subscription",
        "environment": environment,
        "originalPurchaseDate": NOW_MS - 40 * DAY_MS,
        "expiresDate": NOW_MS + 20 * DAY_MS,
    } | changes


def renewal(environment: str = "Sandbox", **changes: Any) -> dict[str, Any]:
    return {"originalTransactionId": ORIGINAL_ID, "autoRenewStatus": 1, "environment": environment} | changes


class StatusApiStub:
    """Answers Get All Subscription Statuses with one subscription, as Apple would; or fails."""

    def __init__(self, chain: AppleTestChain, environment: str = "Sandbox") -> None:
        self.chain = chain
        self.environment = environment
        self.status = 1
        self.renewal: dict[str, Any] = {}
        self.error: Exception | None = None
        self.asked: list[str] = []

    async def get_all_subscription_statuses(self, any_transaction_id: str) -> StatusResponse:
        self.asked.append(any_transaction_id)
        if self.error:
            raise self.error
        item = LastTransactionsItem(
            rawStatus=self.status,
            originalTransactionId=ORIGINAL_ID,
            signedTransactionInfo=self.chain.sign(transaction(self.environment)),
            signedRenewalInfo=self.chain.sign(renewal(self.environment) | self.renewal),
        )
        group = SubscriptionGroupIdentifierItem(subscriptionGroupIdentifier="g1", lastTransactions=[item])
        return StatusResponse(data=[group], bundleId=BUNDLE)


def verifier(chain: AppleTestChain, environment: AppleEnvironment) -> SignedDataVerifier:
    # Online (OCSP) checks off: they would call Apple.
    return SignedDataVerifier([chain.root_der], False, environment, BUNDLE, 1234567890)


def app_store(
    chain: AppleTestChain, production: bool = False
) -> tuple[AppleAppStore, dict[Environment, StatusApiStub]]:
    stubs: dict[Environment, StatusApiStub] = {"sandbox": StatusApiStub(chain)}
    verifiers: dict[Environment, SignedDataVerifier] = {"sandbox": verifier(chain, AppleEnvironment.SANDBOX)}
    if production:
        stubs = {"production": StatusApiStub(chain, "Production"), **stubs}
        verifiers = {"production": verifier(chain, AppleEnvironment.PRODUCTION), **verifiers}
    return AppleAppStore(verifiers, dict(stubs)), stubs


async def test_a_signed_transaction_is_checked_then_read_from_the_status_api(chain: AppleTestChain) -> None:
    store, stubs = app_store(chain)

    found = await store.purchase_of(chain.sign(transaction()))

    assert found is not None
    original_id, purchase = found
    assert original_id == ORIGINAL_ID
    assert stubs["sandbox"].asked == [ORIGINAL_ID]
    assert (purchase.status, purchase.auto_renews, purchase.environment) == ("active", True, "sandbox")
    assert purchase.store_product_id == "com.example.workoutiq.monthly"
    assert purchase.account_id == "7f6c8a5e-2a0e-4d55-9f1e-2c9f8b1d3e4a"  # appAccountToken
    assert purchase.current_period_end == datetime.fromtimestamp((NOW_MS + 20 * DAY_MS) / 1000, UTC)


@pytest.mark.parametrize(
    "signed",
    [
        pytest.param(
            lambda c: c.sign(transaction(), key=ec.generate_private_key(ec.SECP256R1())), id="forged"
        ),
        pytest.param(lambda c: c.sign(transaction(bundleId="com.other.app")), id="another app"),
        pytest.param(lambda c: c.sign(transaction(type="Consumable")), id="not a subscription"),
        pytest.param(lambda c: c.sign(transaction(environment="Production")), id="production on sandbox"),
        pytest.param(lambda c: AppleTestChain().sign(transaction()), id="another root"),
        pytest.param(lambda c: "not.a.jws", id="garbage"),
    ],
)
async def test_a_transaction_that_does_not_check_out_is_no_purchase(
    chain: AppleTestChain, signed: Any
) -> None:
    store, stubs = app_store(chain)

    assert await store.purchase_of(signed(chain)) is None
    assert stubs["sandbox"].asked == []


async def test_production_also_takes_sandbox_purchases_for_app_review(chain: AppleTestChain) -> None:
    store, stubs = app_store(chain, production=True)

    found = await store.purchase_of(chain.sign(transaction("Sandbox")))

    assert found is not None
    assert found[1].environment == "sandbox"
    assert (stubs["sandbox"].asked, stubs["production"].asked) == ([ORIGINAL_ID], [])


@pytest.mark.parametrize(
    ("status", "renewal_changes", "expected"),
    [
        (1, {"autoRenewStatus": 0}, "cancelled"),
        (2, {}, "expired"),
        (3, {}, "on_hold"),
        (4, {"gracePeriodExpiresDate": NOW_MS + 30 * DAY_MS}, "in_grace"),
        (5, {}, "revoked"),
    ],
)
async def test_apples_status_codes_map_to_ours(
    chain: AppleTestChain, status: int, renewal_changes: dict[str, Any], expected: str
) -> None:
    store, stubs = app_store(chain)
    stubs["sandbox"].status = status
    stubs["sandbox"].renewal = renewal_changes

    purchase = await store.fetch(ORIGINAL_ID, "sandbox")

    assert purchase is not None
    assert purchase.status == expected
    if expected == "in_grace":  # access runs to the end of the grace period
        assert purchase.current_period_end == datetime.fromtimestamp((NOW_MS + 30 * DAY_MS) / 1000, UTC)


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (APIException(404), None),  # type: ignore[call-arg]  # mypy misreads the library's __init__
        (APIException(500), StoreUnavailable),  # type: ignore[call-arg]
        (httpx.ConnectError("down"), StoreUnavailable),
    ],
)
async def test_status_api_failures(chain: AppleTestChain, error: Exception, outcome: Any) -> None:
    store, stubs = app_store(chain)
    stubs["sandbox"].error = error

    if outcome is None:
        assert await store.fetch(ORIGINAL_ID, "sandbox") is None
    else:
        with pytest.raises(outcome):
            await store.fetch(ORIGINAL_ID, "sandbox")


def notification(chain: AppleTestChain, **data: Any) -> dict[str, Any]:
    return {
        "notificationType": "DID_RENEW",
        "notificationUUID": "6b2a-uuid",
        "version": "2.0",
        "data": {
            "bundleId": BUNDLE,
            "environment": "Sandbox",
            "signedTransactionInfo": chain.sign(transaction()),
        }
        | data,
    }


async def test_a_genuine_notification_is_read(chain: AppleTestChain) -> None:
    store, _ = app_store(chain)

    notice = await store.notice_of(chain.sign(notification(chain)))

    assert (notice.notification_id, notice.notification_type, notice.original_transaction_id) == (
        "6b2a-uuid",
        "DID_RENEW",
        ORIGINAL_ID,
    )
    assert notice.environment == "sandbox"


@pytest.mark.parametrize(
    "signed",
    [
        pytest.param(
            lambda c: c.sign(notification(c), key=ec.generate_private_key(ec.SECP256R1())), id="forged"
        ),
        pytest.param(lambda c: AppleTestChain().sign(notification(c)), id="another root"),
        pytest.param(lambda c: c.sign(notification(c, bundleId="com.other.app")), id="another app"),
        pytest.param(
            lambda c: c.sign(
                notification(
                    c,
                    signedTransactionInfo=c.sign(transaction(), key=ec.generate_private_key(ec.SECP256R1())),
                )
            ),
            id="forged transaction inside",
        ),
    ],
)
async def test_a_forged_notification_is_refused(chain: AppleTestChain, signed: Any) -> None:
    store, _ = app_store(chain)

    with pytest.raises(NotificationRefused):
        await store.notice_of(signed(chain))


# --- Google Play ---


def subscription_v2(state: str = "SUBSCRIPTION_STATE_ACTIVE", **changes: Any) -> dict[str, Any]:
    return {
        "subscriptionState": state,
        "startTime": "2026-11-01T10:00:00.123456789Z",
        "lineItems": [
            {
                "productId": "premium_monthly",
                "expiryTime": "2026-12-01T10:00:00Z",
                "autoRenewingPlan": {"autoRenewEnabled": True},
            },
        ],
    } | changes


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("SUBSCRIPTION_STATE_ACTIVE", "active"),
        ("SUBSCRIPTION_STATE_IN_GRACE_PERIOD", "in_grace"),
        ("SUBSCRIPTION_STATE_ON_HOLD", "on_hold"),
        ("SUBSCRIPTION_STATE_PAUSED", "on_hold"),
        ("SUBSCRIPTION_STATE_CANCELED", "cancelled"),
        ("SUBSCRIPTION_STATE_EXPIRED", "expired"),
        ("SUBSCRIPTION_STATE_PENDING", None),  # not paid yet: no purchase
        ("SUBSCRIPTION_STATE_UNSPECIFIED", None),
    ],
)
def test_googles_states_map_to_ours(state: str, expected: str | None) -> None:
    purchase = purchase_from(subscription_v2(state))

    assert (purchase.status if purchase else None) == expected


def test_a_google_purchase_is_read_from_its_latest_line_item() -> None:
    later = {"productId": "premium_yearly", "expiryTime": "2027-11-01T10:00:00Z"}
    body = subscription_v2(testPurchase={}, lineItems=[*subscription_v2()["lineItems"], later])

    purchase = purchase_from(body)

    assert purchase is not None
    assert (purchase.store_product_id, purchase.auto_renews, purchase.environment) == (
        "premium_yearly",
        False,
        "sandbox",
    )
    assert purchase.current_period_end == datetime(2027, 11, 1, 10, tzinfo=UTC)
    assert purchase.started_at == datetime(2026, 11, 1, 10, 0, 0, 123456, tzinfo=UTC)


class CredentialsStub:
    def __init__(self) -> None:
        self.token: str | None = None
        self.refreshed = 0

    @property
    def valid(self) -> bool:
        return self.token is not None

    def refresh(self, request: Any) -> None:
        self.refreshed += 1
        self.token = "service-account-access-token"


class KeysStub:
    def __init__(self, key: rsa.RSAPrivateKey) -> None:
        self.public = jwt.PyJWK(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True))

    def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK:
        return self.public


@pytest.fixture(scope="module")
def signing_key() -> rsa.RSAPrivateKey:
    return google_key()


def play(handler: Any, signing_key: rsa.RSAPrivateKey) -> tuple[GooglePlayBilling, CredentialsStub]:
    credentials = CredentialsStub()
    client = GooglePlayBilling(
        "com.example.workoutiq",
        credentials,
        "https://api.example.com/api/v1/webhooks/google-play",
        "pubsub-push@example.iam.gserviceaccount.com",
        httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        KeysStub(signing_key),
    )
    return client, credentials


async def test_a_play_purchase_is_read_with_the_service_accounts_token(
    signing_key: rsa.RSAPrivateKey,
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=subscription_v2())

    client, credentials = play(handler, signing_key)

    first = await client.fetch("token/with+odd=chars")
    await client.fetch("token-2")

    assert first is not None
    assert first.status == "active"
    assert credentials.refreshed == 1  # reused while valid
    assert requests[0].headers["Authorization"] == "Bearer service-account-access-token"
    assert requests[0].url.raw_path.endswith(
        b"/applications/com.example.workoutiq/purchases/subscriptionsv2/tokens/token%2Fwith%2Bodd%3Dchars"
    )


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(httpx.Response(200, content=b"<html>"), id="not JSON"),
        pytest.param(httpx.Response(200, json=subscription_v2(startTime=None)), id="no start time"),
        pytest.param(
            httpx.Response(200, json=subscription_v2(lineItems=[{"productId": "premium_monthly"}])),
            id="no expiry time",
        ),
    ],
)
async def test_an_answer_google_garbled_is_store_unavailable(
    signing_key: rsa.RSAPrivateKey, answer: httpx.Response
) -> None:
    client, _ = play(lambda request: answer, signing_key)

    with pytest.raises(StoreUnavailable):
        await client.fetch("token")


def test_the_account_named_on_a_google_purchase_is_read() -> None:
    named = purchase_from(subscription_v2(externalAccountIdentifiers={"obfuscatedExternalAccountId": "u-1"}))
    unnamed = purchase_from(subscription_v2())

    assert named is not None
    assert unnamed is not None
    assert (named.account_id, unnamed.account_id) == ("u-1", None)


@pytest.mark.parametrize(
    ("status", "outcome"), [(404, None), (410, None), (400, None), (500, StoreUnavailable)]
)
async def test_play_api_answers(signing_key: rsa.RSAPrivateKey, status: int, outcome: Any) -> None:
    client, _ = play(lambda request: httpx.Response(status, json={}), signing_key)

    if outcome is None:
        assert await client.fetch("token") is None
    else:
        with pytest.raises(outcome):
            await client.fetch("token")


async def test_an_unreachable_play_api_is_store_unavailable_without_the_token(
    signing_key: rsa.RSAPrivateKey,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}")

    client, _ = play(handler, signing_key)

    with pytest.raises(StoreUnavailable) as raised:
        await client.fetch("secret-token")
    assert raised.value.__cause__ is None
    assert "secret-token" not in repr(raised.value)


async def test_a_genuine_push_token_passes(signing_key: rsa.RSAPrivateKey) -> None:
    client, _ = play(lambda request: httpx.Response(500), signing_key)

    await client.check_push(f"Bearer {google_oidc_token(signing_key)}")


@pytest.mark.parametrize(
    "authorization",
    [
        pytest.param(lambda key: f"Bearer {google_oidc_token(google_key())}", id="signed by another key"),
        pytest.param(
            lambda key: f"Bearer {google_oidc_token(key, aud='https://evil.example')}", id="audience"
        ),
        pytest.param(lambda key: f"Bearer {google_oidc_token(key, iss='https://evil.example')}", id="issuer"),
        pytest.param(lambda key: f"Bearer {google_oidc_token(key, email='me@evil.example')}", id="email"),
        pytest.param(lambda key: f"Bearer {google_oidc_token(key, email_verified=False)}", id="unverified"),
        pytest.param(lambda key: f"Bearer {google_oidc_token(key, exp=int(time.time()) - 60)}", id="expired"),
        pytest.param(
            lambda key: "Bearer " + jwt.encode({"email": "x"}, "a-shared-secret-of-32-bytes-long!!", "HS256"),
            id="HS256",
        ),
        pytest.param(lambda key: google_oidc_token(key), id="no Bearer"),
        pytest.param(lambda key: None, id="no header"),
    ],
)
async def test_a_forged_push_token_is_refused(signing_key: rsa.RSAPrivateKey, authorization: Any) -> None:
    client, _ = play(lambda request: httpx.Response(500), signing_key)

    with pytest.raises(NotificationRefused):
        await client.check_push(authorization(signing_key))


def test_google_timestamps_with_nanoseconds_parse() -> None:
    assert datetime.fromisoformat("2026-11-01T10:00:00.123456789Z") - datetime(
        2026, 11, 1, 10, tzinfo=UTC
    ) < (timedelta(seconds=1))
