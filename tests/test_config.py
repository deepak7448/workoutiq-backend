import pytest
from pydantic import ValidationError

from app.clients.email import ConsoleEmailClient
from app.core.config import Settings

REAL_LOOKING_KEYS = '[{"kid":"k1","secret":"fake-test-secret-that-is-long-enough-0123456789"}]'
REAL_LOOKING_SECRET = "fake-test-pepper-that-is-long-enough-0123456789"
PLACEHOLDER_KEYS = '[{"kid":"k1","secret":"change-me-32-bytes-minimum"}]'


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """A complete, valid environment; each test removes or changes one thing."""
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@localhost:5432/db")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/2")
    monkeypatch.setenv("JWT_KEYS", REAL_LOOKING_KEYS)
    monkeypatch.setenv("OTP_PEPPER", REAL_LOOKING_SECRET)
    monkeypatch.setenv("LOG_HASH_SALT", REAL_LOOKING_SECRET)
    monkeypatch.setenv("ENV", "dev")
    return monkeypatch


def load() -> Settings:
    # Ignore the developer's .env so only the test's env vars count.
    return Settings(_env_file=None)


def test_valid_env_loads(env: pytest.MonkeyPatch) -> None:
    assert load().redis_url == "redis://localhost:6379/2"


def test_missing_required_var_names_it(env: pytest.MonkeyPatch) -> None:
    env.delenv("DATABASE_URL")

    with pytest.raises(ValidationError, match="database_url"):
        load()


def test_errors_never_print_the_secrets(env: pytest.MonkeyPatch) -> None:
    env.setenv("ENV", "prod")

    with pytest.raises(ValidationError) as error:
        load()

    assert REAL_LOOKING_SECRET not in str(error.value)


def test_env_has_no_default(env: pytest.MonkeyPatch) -> None:
    env.delenv("ENV")

    with pytest.raises(ValidationError, match="env"):
        load()


@pytest.mark.parametrize("stage", ["dev", "test"])
def test_dev_and_test_refuse_a_remote_database(env: pytest.MonkeyPatch, stage: str) -> None:
    env.setenv("ENV", stage)
    env.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db.example.com:5432/db")

    with pytest.raises(ValidationError, match="local DATABASE_URL"):
        load()


@pytest.mark.parametrize(
    ("keys", "message"),
    [
        ("[]", "at least 1"),
        (f"[{REAL_LOOKING_KEYS[1:-1]}, {REAL_LOOKING_KEYS[1:-1]}]", "kid"),
    ],
    ids=["no keys", "duplicate kid"],
)
def test_jwt_keys_need_one_key_and_unique_kids(env: pytest.MonkeyPatch, keys: str, message: str) -> None:
    env.setenv("JWT_KEYS", keys)

    with pytest.raises(ValidationError, match=message):
        load()


@pytest.mark.parametrize("stage", ["staging", "prod"])
def test_placeholder_jwt_key_refused_outside_dev(env: pytest.MonkeyPatch, stage: str) -> None:
    env.setenv("ENV", stage)
    env.setenv("JWT_KEYS", PLACEHOLDER_KEYS)

    with pytest.raises(ValidationError, match="placeholder"):
        load()


def test_short_jwt_key_refused_in_prod(env: pytest.MonkeyPatch) -> None:
    env.setenv("ENV", "prod")
    env.setenv("JWT_KEYS", '[{"kid":"k1","secret":"too-short"}]')

    with pytest.raises(ValidationError, match="32 bytes"):
        load()


def test_placeholder_jwt_key_allowed_in_dev(env: pytest.MonkeyPatch) -> None:
    env.setenv("JWT_KEYS", PLACEHOLDER_KEYS)

    assert load().env == "dev"


@pytest.mark.parametrize("name", ["OTP_PEPPER", "LOG_HASH_SALT"])
def test_placeholder_pepper_or_salt_refused_in_prod(env: pytest.MonkeyPatch, name: str) -> None:
    env.setenv("ENV", "prod")
    env.setenv(name, "change-me-to-a-random-secret-of-32-bytes-or-more")

    with pytest.raises(ValidationError, match=name):
        load()


def test_console_email_refused_in_prod(env: pytest.MonkeyPatch) -> None:
    # Real keys pass; only the missing email provider (DECISIONS D-5) stops prod today.
    env.setenv("ENV", "prod")

    with pytest.raises(ValidationError, match="EMAIL_PROVIDER=console"):
        load()


def test_console_email_client_refuses_outside_dev() -> None:
    with pytest.raises(RuntimeError, match="ENV=dev"):
        ConsoleEmailClient("staging")
