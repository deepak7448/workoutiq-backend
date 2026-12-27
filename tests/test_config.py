from pathlib import Path

import pytest
from pydantic import ValidationError

from app.clients.email import ConsoleEmail
from app.core.config import BACKEND_DIR, Settings

REAL_LOOKING_KEYS = '[{"kid":"k1","secret":"fake-test-secret-that-is-long-enough-0123456789"}]'
REAL_LOOKING_SECRET = "fake-test-pepper-that-is-long-enough-0123456789"
PLACEHOLDER_KEYS = '[{"kid":"k1","secret":"change-me-32-bytes-minimum"}]'


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """A complete, valid environment (database TLS and a separate cache Redis, as staging and prod need);
    each test removes or changes one thing."""
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@localhost:5432/db?ssl=require")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/2")
    monkeypatch.setenv("CACHE_REDIS_URL", "redis://localhost:6380/4")
    monkeypatch.setenv("JWT_KEYS", REAL_LOOKING_KEYS)
    monkeypatch.setenv("OTP_PEPPER", REAL_LOOKING_SECRET)
    monkeypatch.setenv("LOG_HASH_SALT", REAL_LOOKING_SECRET)
    monkeypatch.setenv("VIDEO_ENCODER_URL", "http://encoder.workoutiq.internal:8080")
    monkeypatch.setenv("ADMIN_ORIGIN", "https://admin.example.com")
    monkeypatch.setenv("ALLOWED_HOSTS", '["api.example.com"]')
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


def smtp(env: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    env.setenv("EMAIL_BACKEND", "smtp")
    env.setenv("SMTP_HOST", "smtp.example.com")
    env.setenv("SMTP_FROM", "workoutIQ <no-reply@example.com>")
    return env


@pytest.mark.parametrize("stage", ["staging", "prod"])
def test_console_email_refused_online(env: pytest.MonkeyPatch, stage: str) -> None:
    env.setenv("ENV", stage)

    with pytest.raises(ValidationError, match="EMAIL_BACKEND=console"):
        load()


def test_prod_starts_with_smtp(env: pytest.MonkeyPatch) -> None:
    smtp(env).setenv("ENV", "prod")

    settings = load()

    assert settings.smtp_security == "starttls"
    assert settings.smtp_port == 587


@pytest.mark.parametrize("missing", ["SMTP_HOST", "SMTP_FROM"])
def test_smtp_needs_host_and_sender(env: pytest.MonkeyPatch, missing: str) -> None:
    smtp(env).delenv(missing)

    with pytest.raises(ValidationError, match="SMTP_HOST and SMTP_FROM"):
        load()


@pytest.mark.parametrize("only", ["SMTP_USERNAME", "SMTP_PASSWORD"])
def test_smtp_login_needs_both_halves(env: pytest.MonkeyPatch, only: str) -> None:
    smtp(env).setenv(only, "fake-test-value")

    with pytest.raises(ValidationError, match="together"):
        load()


def test_an_empty_smtp_password_counts_as_missing(env: pytest.MonkeyPatch) -> None:
    smtp(env).setenv("SMTP_USERNAME", "fake-test-user")
    env.setenv("SMTP_PASSWORD", "")

    with pytest.raises(ValidationError, match="together"):
        load()


def test_plain_text_smtp_refused_in_prod(env: pytest.MonkeyPatch) -> None:
    smtp(env).setenv("ENV", "prod")
    env.setenv("SMTP_SECURITY", "none")

    with pytest.raises(ValidationError, match="SMTP_SECURITY=none"):
        load()


def test_dev_may_use_smtp_in_plain_text(env: pytest.MonkeyPatch) -> None:
    smtp(env).setenv("SMTP_SECURITY", "none")

    assert load().email_backend == "smtp"


def test_console_email_client_refuses_outside_dev(env: pytest.MonkeyPatch) -> None:
    with pytest.raises(RuntimeError, match="ENV=dev"):
        ConsoleEmail(load().model_copy(update={"env": "staging"}))


@pytest.mark.parametrize("name", ["APP_PUBLIC_URL", "EMAIL_LOGO_URL"])
def test_email_links_must_be_https(env: pytest.MonkeyPatch, name: str) -> None:
    env.setenv(name, "http://app.example.com")

    with pytest.raises(ValidationError, match="https://"):
        load()


def test_email_links_are_off_by_default(env: pytest.MonkeyPatch) -> None:
    env.setenv("APP_PUBLIC_URL", "")

    settings = load()

    assert settings.app_public_url is None
    assert settings.email_logo_url is None


@pytest.mark.parametrize("value", ["change-me", "CHANGE-ME-smtp"])
@pytest.mark.parametrize("name", ["SMTP_USERNAME", "SMTP_PASSWORD"])
def test_placeholder_smtp_login_refused_in_prod(env: pytest.MonkeyPatch, name: str, value: str) -> None:
    smtp(env).setenv("ENV", "prod")
    env.setenv("SMTP_USERNAME", "fake-test-user")
    env.setenv("SMTP_PASSWORD", "fake-test-password")
    env.setenv(name, value)

    with pytest.raises(ValidationError, match="placeholder"):
        load()


def test_tls_on_the_starttls_port_is_refused(env: pytest.MonkeyPatch) -> None:
    smtp(env).setenv("SMTP_SECURITY", "tls")

    with pytest.raises(ValidationError, match="465"):
        load()

    env.setenv("SMTP_PORT", "465")
    assert load().smtp_port == 465


@pytest.mark.parametrize(
    ("name", "value"),
    [("SMTP_PORT", "0"), ("SMTP_PORT", "65536"), ("SMTP_TIMEOUT_S", "0.5"), ("SMTP_TIMEOUT_S", "61")],
)
def test_smtp_port_and_timeout_are_bounded(env: pytest.MonkeyPatch, name: str, value: str) -> None:
    smtp(env).setenv(name, value)

    with pytest.raises(ValidationError, match=name.lower()):
        load()


TOKEN_LIFETIME_BOUNDS = {
    "ACCESS_TOKEN_TTL_S": (60, 900),
    "REFRESH_TOKEN_TTL_DAYS": (1, 90),
    "ADMIN_REFRESH_TOKEN_TTL_HOURS": (1, 168),
}
JUST_OUTSIDE = [(name, low - 1) for name, (low, _) in TOKEN_LIFETIME_BOUNDS.items()] + [
    (name, high + 1) for name, (_, high) in TOKEN_LIFETIME_BOUNDS.items()
]
AT_THE_EDGE = [(name, edge) for name, edges in TOKEN_LIFETIME_BOUNDS.items() for edge in edges]


@pytest.mark.parametrize(("name", "value"), JUST_OUTSIDE)
def test_token_lifetimes_are_bounded(env: pytest.MonkeyPatch, name: str, value: int) -> None:
    env.setenv(name, str(value))

    with pytest.raises(ValidationError, match=name.lower()):
        load()


@pytest.mark.parametrize(("name", "value"), AT_THE_EDGE)
def test_token_lifetimes_at_their_bounds_load(env: pytest.MonkeyPatch, name: str, value: int) -> None:
    env.setenv(name, str(value))

    assert getattr(load(), name.lower()) == value


def test_default_token_lifetimes_load(env: pytest.MonkeyPatch) -> None:
    settings = load()

    assert (settings.access_token_ttl_s, settings.refresh_token_ttl_days) == (900, 30)
    assert settings.admin_refresh_token_ttl_hours == 168


# --- the AI coach (DECISIONS D-2) ---


@pytest.mark.parametrize("stage", ["staging", "prod"])
def test_a_placeholder_ai_key_is_refused_online(env: pytest.MonkeyPatch, stage: str) -> None:
    smtp(env).setenv("ENV", stage)
    env.setenv("AI_API_KEY", "change-me-groq-key")
    env.setenv("AI_MODEL", "openai/gpt-oss-120b")

    with pytest.raises(ValidationError, match="AI_API_KEY is a placeholder") as error:
        load()

    assert "change-me-groq-key" not in str(error.value)


def test_prod_starts_with_a_real_looking_ai_key_or_none(env: pytest.MonkeyPatch) -> None:
    smtp(env).setenv("ENV", "prod")
    assert load().ai_api_key is None  # the coach answers 503 coach_disabled

    env.setenv("AI_API_KEY", "fake-test-groq-key-0123456789")
    env.setenv("AI_MODEL", "openai/gpt-oss-120b")
    settings = load()

    assert settings.ai_api_key is not None
    assert "fake-test-groq-key" not in repr(settings)


def test_an_ai_key_needs_a_model(env: pytest.MonkeyPatch) -> None:
    env.setenv("AI_API_KEY", "fake-test-groq-key-0123456789")

    with pytest.raises(ValidationError, match="AI_API_KEY needs AI_MODEL") as error:
        load()

    assert "fake-test-groq-key" not in str(error.value)


@pytest.mark.parametrize(
    "name", ["LANGSMITH_TRACING", "LANGSMITH_TRACING_V2", "LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2"]
)
@pytest.mark.parametrize("value", ["true", "false", "1"])
def test_any_langsmith_tracing_variable_is_refused(env: pytest.MonkeyPatch, name: str, value: str) -> None:
    # Any value: the libraries' own reading of it changes between versions.
    env.setenv(name, value)

    with pytest.raises(ValidationError, match=f"{name} would send coach chats to LangSmith"):
        load()


def test_an_empty_tracing_variable_is_allowed(env: pytest.MonkeyPatch) -> None:
    env.setenv("LANGSMITH_TRACING", "")

    assert load().env == "dev"


def test_groq_log_is_refused(env: pytest.MonkeyPatch) -> None:
    env.setenv("GROQ_LOG", "debug")

    with pytest.raises(ValidationError, match="GROQ_LOG"):
        load()


@pytest.mark.parametrize("stage", ["staging", "prod"])
def test_debug_logging_is_refused_online(env: pytest.MonkeyPatch, stage: str) -> None:
    smtp(env).setenv("ENV", stage)
    env.setenv("LOG_LEVEL", "debug")

    with pytest.raises(ValidationError, match="LOG_LEVEL=debug"):
        load()


# --- the stores (DECISIONS D-4) ---

PLAY = {
    "PLAY_PACKAGE_NAME": "com.example.workoutiq",
    "PLAY_SERVICE_ACCOUNT_JSON": '{"type": "service_account", "private_key": "fake-test-key-0123456789"}',
    "PLAY_PUSH_AUDIENCE": "https://api.example.com/api/v1/webhooks/google-play",
    "PLAY_PUSH_SERVICE_ACCOUNT": "pubsub-push@example.iam.gserviceaccount.com",
}
APPSTORE = {
    "APPSTORE_BUNDLE_ID": "com.example.workoutiq",
    "APPSTORE_ISSUER_ID": "fake-test-issuer",
    "APPSTORE_KEY_ID": "FAKETEST01",
    "APPSTORE_PRIVATE_KEY": "fake-test-p8-key-0123456789",
}


def stores(env: pytest.MonkeyPatch, **changes: str) -> pytest.MonkeyPatch:
    for name, value in (PLAY | APPSTORE | changes).items():
        env.setenv(name, value)
    return env


def test_both_stores_load_with_their_product_ids(env: pytest.MonkeyPatch) -> None:
    stores(env, PLAY_PRODUCT_IDS='{"monthly": "premium_monthly"}')

    settings = load()

    assert settings.play_product_ids == {"monthly": "premium_monthly"}
    assert settings.appstore_environment == "sandbox"
    assert "fake-test-p8-key" not in repr(settings)


@pytest.mark.parametrize("missing", [*PLAY, *APPSTORE])
def test_a_store_is_set_up_whole_or_not_at_all(env: pytest.MonkeyPatch, missing: str) -> None:
    stores(env).delenv(missing)

    with pytest.raises(ValidationError, match="are set together or not at all"):
        load()


@pytest.mark.parametrize("stage", ["staging", "prod"])
@pytest.mark.parametrize(
    "change",
    [
        {"PLAY_SERVICE_ACCOUNT_JSON": '{"private_key": "change-me"}'},
        {"APPSTORE_PRIVATE_KEY": "change-me"},
        {"APPSTORE_KEY_ID": "CHANGE-ME"},
        {"PLAY_PRODUCT_IDS": '{"monthly": "change-me-monthly"}'},
    ],
)
def test_placeholder_store_settings_are_refused_online(
    env: pytest.MonkeyPatch, stage: str, change: dict[str, str]
) -> None:
    stores(smtp(env), APPSTORE_ENVIRONMENT="production", APPSTORE_APP_APPLE_ID="123", **change).setenv(
        "ENV", stage
    )

    with pytest.raises(ValidationError, match="PLAY_\\* or APPSTORE_\\* setting is a placeholder") as error:
        load()

    assert "change-me" not in str(error.value).lower()


def test_placeholder_store_settings_are_fine_in_dev(env: pytest.MonkeyPatch) -> None:
    stores(env, APPSTORE_PRIVATE_KEY="change-me")

    assert load().appstore_bundle_id == "com.example.workoutiq"


def test_prod_refuses_the_app_store_sandbox(env: pytest.MonkeyPatch) -> None:
    stores(smtp(env)).setenv("ENV", "prod")

    with pytest.raises(ValidationError, match="APPSTORE_ENVIRONMENT=sandbox; ENV=prod needs production"):
        load()


def test_app_store_production_needs_the_apps_apple_id(env: pytest.MonkeyPatch) -> None:
    stores(env, APPSTORE_ENVIRONMENT="production")

    with pytest.raises(ValidationError, match="needs APPSTORE_APP_APPLE_ID"):
        load()


def test_prod_starts_without_stores(env: pytest.MonkeyPatch) -> None:
    smtp(env).setenv("ENV", "prod")

    settings = load()

    assert (settings.play_package_name, settings.appstore_bundle_id) == (None, None)


# --- every secret, checked together (phase 11 security pass) ---

# One placeholder per secret a server is given; staging and prod must refuse each one.
PLACEHOLDER_SECRETS = {
    "JWT_KEYS": PLACEHOLDER_KEYS,
    "OTP_PEPPER": "change-me-otp-pepper-32-bytes-minimum",
    "LOG_HASH_SALT": "change-me-log-salt-32-bytes-minimum",
    "SMTP_USERNAME": "change-me",
    "SMTP_PASSWORD": "change-me",
    "S3_ACCESS_KEY_ID": "change-me",
    "S3_SECRET_ACCESS_KEY": "change-me",
    "AI_API_KEY": "change-me",
    "GOOGLE_CLIENT_SECRET": "change-me",
    "PLAY_SERVICE_ACCOUNT_JSON": '{"private_key": "change-me"}',
    "APPSTORE_PRIVATE_KEY": "change-me",
    "CRON_SECRET": "change-me-to-a-random-secret-of-32-bytes",
    "DATABASE_URL": "postgresql+asyncpg://app:change-me@db.example.com:5432/workoutiq",
    "REDIS_URL": "rediss://default:change-me@redis.example.com:6379/0",
    "CACHE_REDIS_URL": "rediss://default:change-me@cache.example.com:6379/0",
}
# Each half-pair setting needs its partner to load at all.
PARTNERS = {
    "SMTP_USERNAME": {"SMTP_PASSWORD": "fake-test-smtp-password"},
    "SMTP_PASSWORD": {"SMTP_USERNAME": "fake-test-user"},
    "S3_ACCESS_KEY_ID": {"S3_SECRET_ACCESS_KEY": "fake-test-s3-secret"},
    "S3_SECRET_ACCESS_KEY": {"S3_ACCESS_KEY_ID": "fake-test-s3-key"},
    "AI_API_KEY": {"AI_MODEL": "fake-model"},
}


def test_every_secret_setting_is_in_the_placeholder_list() -> None:
    """A new SecretStr setting must be added above (and refused as a placeholder online)."""
    secret_fields = {
        name.upper()
        for name, field in Settings.model_fields.items()
        if "SecretStr" in str(field.annotation) and not name.startswith("test_")
    }

    assert secret_fields <= set(PLACEHOLDER_SECRETS)


@pytest.mark.parametrize("stage", ["staging", "prod"])
@pytest.mark.parametrize("name", list(PLACEHOLDER_SECRETS))
def test_a_placeholder_secret_is_refused_online(env: pytest.MonkeyPatch, stage: str, name: str) -> None:
    settings = PLAY if name.startswith("PLAY_") else APPSTORE if name.startswith("APPSTORE_") else {}
    for key, value in (settings | PARTNERS.get(name, {}) | {name: PLACEHOLDER_SECRETS[name]}).items():
        smtp(env).setenv(key, value)
    env.setenv("ENV", stage)

    with pytest.raises(ValidationError, match="placeholder") as error:
        load()

    assert "change-me" not in str(error.value).lower()


def test_prod_starts_without_the_video_encoder_with_videos_off(env: pytest.MonkeyPatch) -> None:
    """Not required (user, 2026-12-18): prod never runs ffmpeg in the worker, so video uploads are refused."""
    smtp(env).setenv("ENV", "prod")
    env.delenv("VIDEO_ENCODER_URL")

    assert load().video_uploads_on is False
    env.setenv("VIDEO_ENCODER_URL", "http://encoder.workoutiq.internal:8080")
    assert load().video_uploads_on is True


def test_inline_jobs_in_prod_need_a_real_cron_secret_but_no_encoder(env: pytest.MonkeyPatch) -> None:
    """Without the secret the nightly purge never runs; without an encoder videos are refused instead."""
    smtp(env).setenv("ENV", "prod")
    env.setenv("JOBS_MODE", "inline")
    env.delenv("VIDEO_ENCODER_URL")

    with pytest.raises(ValidationError, match="CRON_SECRET"):
        load()
    env.setenv("CRON_SECRET", "change-me-to-a-random-secret-of-32-bytes")
    with pytest.raises(ValidationError, match="CRON_SECRET"):
        load()
    env.setenv("CRON_SECRET", REAL_LOOKING_SECRET)
    assert load().video_uploads_on is False


def test_jobs_run_in_worker_processes_by_default(env: pytest.MonkeyPatch) -> None:
    env.delenv("VIDEO_ENCODER_URL")

    assert (load().jobs_mode, load().cron_secret, load().video_uploads_on) == ("worker", None, True)


def test_dev_needs_no_video_encoder(env: pytest.MonkeyPatch) -> None:
    env.delenv("VIDEO_ENCODER_URL")

    assert load().video_encoder_url is None


def test_trusting_every_proxy_is_refused_online(env: pytest.MonkeyPatch) -> None:
    smtp(env).setenv("ENV", "prod")
    env.setenv("FORWARDED_ALLOW_IPS", "*")

    with pytest.raises(ValidationError, match="FORWARDED_ALLOW_IPS"):
        load()


@pytest.mark.parametrize("stage", ["staging", "prod"])
def test_a_plain_http_admin_origin_is_refused_online(env: pytest.MonkeyPatch, stage: str) -> None:
    smtp(env).setenv("ENV", stage)
    env.setenv("ADMIN_ORIGIN", "http://admin.example.com")

    with pytest.raises(ValidationError, match="ADMIN_ORIGIN"):
        load()


def test_the_load_balancers_subnets_are_fine_online(env: pytest.MonkeyPatch) -> None:
    smtp(env).setenv("ENV", "prod")
    env.setenv("FORWARDED_ALLOW_IPS", "10.20.0.0/24,10.20.1.0/24")

    assert load().forwarded_allow_ips == "10.20.0.0/24,10.20.1.0/24"


@pytest.mark.parametrize(
    "hosts", ['["*"]', '["*.example.com"]', '["api.example.com","localhost"]', '["127.0.0.1"]']
)
def test_a_wildcard_or_local_allowed_host_is_refused_online(env: pytest.MonkeyPatch, hosts: str) -> None:
    smtp(env).setenv("ENV", "prod")
    env.setenv("ALLOWED_HOSTS", hosts)

    with pytest.raises(ValidationError, match="ALLOWED_HOSTS"):
        load()


def test_the_default_allowed_hosts_are_refused_online(env: pytest.MonkeyPatch) -> None:
    smtp(env).setenv("ENV", "staging")
    env.delenv("ALLOWED_HOSTS")

    with pytest.raises(ValidationError, match="ALLOWED_HOSTS"):
        load()


def test_no_allowed_hosts_is_refused(env: pytest.MonkeyPatch) -> None:
    env.setenv("ALLOWED_HOSTS", "[]")

    with pytest.raises(ValidationError, match="allowed_hosts"):
        load()


def test_the_api_domain_is_fine_online(env: pytest.MonkeyPatch) -> None:
    smtp(env).setenv("ENV", "prod")

    assert load().allowed_hosts == ["api.example.com"]


def test_the_env_file_is_found_from_any_folder() -> None:
    assert Settings.model_config["env_file"] == BACKEND_DIR / ".env"


# --- database TLS and the separate cache Redis online (security review M1, M4) ---


def test_prod_accepts_plain_redis(env: pytest.MonkeyPatch) -> None:
    """Redis without TLS is an accepted risk (user decision 2026-12-27)."""
    smtp(env).setenv("ENV", "prod")

    assert load().redis_url.startswith("redis://")


@pytest.mark.parametrize("stage", ["staging", "prod"])
@pytest.mark.parametrize("query", ["", "?ssl=prefer", "?ssl=disable", "?sslmode=require"])
def test_a_database_without_tls_is_refused_online(env: pytest.MonkeyPatch, stage: str, query: str) -> None:
    smtp(env).setenv("ENV", stage)
    env.setenv("DATABASE_URL", f"postgresql+asyncpg://u:p@db.example.com:5432/db{query}")

    with pytest.raises(ValidationError, match=r"DATABASE_URL needs \?ssl=require"):
        load()


@pytest.mark.parametrize("mode", ["require", "verify-ca", "verify-full"])
def test_an_encrypted_database_starts_in_prod(env: pytest.MonkeyPatch, mode: str) -> None:
    smtp(env).setenv("ENV", "prod")
    env.setenv("DATABASE_URL", f"postgresql+asyncpg://u:p@db.example.com:5432/db?ssl={mode}")

    assert load().database_tls_on


def test_a_root_certificate_is_enough_for_tls(env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """verify-full comes from the CA file, so the URL needs no `ssl=`; the file must exist."""
    smtp(env).setenv("ENV", "prod")
    env.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db.example.com:5432/db")
    env.setenv("DATABASE_SSL_ROOT_CERT", str(tmp_path / "missing.crt"))
    with pytest.raises(ValidationError, match="database_ssl_root_cert"):
        load()

    (tmp_path / "missing.crt").write_text("a CA certificate")
    assert load().database_ssl_root_cert == tmp_path / "missing.crt"


def test_a_relative_ca_path_is_the_backend_folders(env: pytest.MonkeyPatch) -> None:
    env.setenv("DATABASE_SSL_ROOT_CERT", "pyproject.toml")  # any file that is there

    assert load().database_ssl_root_cert == BACKEND_DIR / "pyproject.toml"


@pytest.mark.parametrize("stage", ["staging", "prod"])
@pytest.mark.parametrize(
    "cache_url",
    ["redis://localhost:6379/2", "redis://localhost:6379/9", "redis://other:secret@localhost/1"],
    ids=["same URL", "same server, other DB", "default port"],
)
def test_the_cache_needs_its_own_redis_online(env: pytest.MonkeyPatch, stage: str, cache_url: str) -> None:
    smtp(env).setenv("ENV", stage)
    env.setenv("CACHE_REDIS_URL", cache_url)

    with pytest.raises(ValidationError, match="same Redis server") as error:
        load()

    assert "secret" not in str(error.value)


def test_dev_may_share_one_plain_text_redis(env: pytest.MonkeyPatch) -> None:
    env.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@localhost:5432/db")
    env.setenv("REDIS_URL", "redis://localhost:6379/1")
    env.setenv("CACHE_REDIS_URL", "redis://localhost:6379/9")

    assert load().database_tls_on is False
