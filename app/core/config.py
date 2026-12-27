import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Self
from urllib.parse import parse_qs, urlsplit

from pydantic import BaseModel, Field, FilePath, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# HS256 keys and HMAC peppers shorter than this are guessable (RFC 7518 §3.2).
MIN_SECRET_BYTES = 32
PLACEHOLDER_MARK = "change-me"
BACKEND_DIR = Path(__file__).resolve().parents[2]
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
# LangChain sends every chat to LangSmith when one of these is set (LANGSMITH_TRACING, LANGCHAIN_TRACING_V2…).
TRACING_ENV = re.compile(r"^(LANGSMITH|LANGCHAIN)_TRACING(_V2)?$")
# asyncpg's `ssl=` modes that always encrypt ("prefer", its default, quietly falls back to plain text).
ENCRYPTED_DB_MODES = ("require", "verify-ca", "verify-full")
# Every redis-py client's options: a Redis that stops answering fails a request in seconds instead of hanging
# it; dead pooled connections are found by a PING before use after 30 s idle (NAT and the host drop idle TCP
# connections).
REDIS_TIMEOUT_S = 2
REDIS_OPTIONS: dict[str, Any] = {
    "socket_timeout": REDIS_TIMEOUT_S,
    "socket_connect_timeout": REDIS_TIMEOUT_S,
    "health_check_interval": 30,
}


def redis_server(url: str) -> tuple[str | None, int]:
    parts = urlsplit(url)
    return parts.hostname, parts.port or 6379


class JwtKey(BaseModel):
    kid: str
    secret: str


def is_placeholder(value: str) -> bool:
    return PLACEHOLDER_MARK in value.lower()  # "CHANGE-ME" too


class Settings(BaseSettings):
    """All configuration comes from `workoutiq-backend/.env`, or from env vars, which win (staging and prod
    have no `.env`). There are no secrets in code."""

    # hide_input_in_errors: a startup error would otherwise print every setting, keys included.
    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )

    # No default: a server must say where it runs, so a forgotten ENV can't fall back to dev rules.
    env: Literal["dev", "test", "staging", "prod"]
    log_level: Literal["debug", "info", "warning", "error"] = "info"
    database_url: str
    # The CA file the database's certificate must chain to (Supabase: Database settings → SSL certificate).
    # Set = verify-full (encrypted, and the server proves it is the host in DATABASE_URL). Unset = the URL's
    # own `?ssl=` decides; staging and prod then need at least `ssl=require` (encrypted, server unchecked).
    database_ssl_root_cert: FilePath | None = None
    # Connections per engine: at most pool + overflow = 6. Supabase's session pooler gives one user its pool
    # size (15 on the smallest compute) and refuses clients beyond it. With JOBS_MODE=inline the API and the
    # jobs worker each have an engine (12; the video worker adds 6 only with an encoder), leaving room for a
    # deploy's old and new instance overlapping briefly. Raise both with the compute's pool size.
    db_pool_size: int = Field(4, ge=1, le=50)
    db_max_overflow: int = Field(2, ge=0, le=50)
    redis_url: str
    # Catalogue response cache: a separate Redis DB (production: its own instance with maxmemory +
    # allkeys-lru), so evictions never touch sessions, rate limits or jobs (ARCHITECTURE §19).
    cache_redis_url: str
    # The backend's copy of fitzone-design/data (`make seed-sync`; DATA_MODEL §17).
    seed_data_dir: Path = BACKEND_DIR / "seed_data"
    # Only `python -m app.seed --with-demo` reads it (dev and staging); never taken from demo.json.
    demo_password: str | None = None

    # The first key signs; every key verifies, so a new key can be put first and the old one dropped later.
    jwt_keys: list[JwtKey] = Field(min_length=1)
    # Bounded so a typo can't start the server with week-long or zero lifetimes (sign-in review R5). The
    # access token stays at most 15 min: a sign-out or suspension blocks it in Redis, and this caps how long
    # one missed block can last.
    access_token_ttl_s: int = Field(900, ge=60, le=900)
    refresh_token_ttl_days: int = Field(30, ge=1, le=90)
    # Staff sign-ins end 7 days (168 h) after login, refreshing or not (12 h from 2026-12-23; user 2026-12-27:
    # 1 week).
    admin_refresh_token_ttl_hours: int = Field(168, ge=1, le=168)
    # HMAC key for sign-up and reset codes; the database never holds a code it could give back.
    otp_pepper: str
    # Salt for hashing user ids in logs.
    log_hash_salt: str
    admin_origin: str = "http://localhost:3000"
    # The Host names this API answers to (TrustedHostMiddleware): a JSON list, like JWT_KEYS. "testserver" is
    # httpx's test host. Staging and prod set the API domain (infra/) and refuse these defaults.
    allowed_hosts: list[str] = Field(["localhost", "127.0.0.1", "testserver"], min_length=1)
    # Uvicorn reads this itself (X-Forwarded-For is trusted only from these addresses or networks); it is
    # declared here only so staging and prod can refuse "*", which would take the client's own claim as its
    # IP and let anyone dodge the per-IP rate limits.
    forwarded_allow_ips: str = "127.0.0.1"
    # Email (DECISIONS D-5: provider-neutral SMTP). "console" prints codes: staging and prod refuse it.
    email_backend: Literal["console", "smtp"] = "console"
    smtp_host: str | None = None
    smtp_port: int = Field(587, ge=1, le=65535)
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_from: str | None = None  # e.g. "workoutIQ <no-reply@example.com>"
    # "none" sends in plain text: only for a local test server, refused in staging and prod.
    smtp_security: Literal["starttls", "tls", "none"] = "starttls"
    smtp_timeout_s: float = Field(10, ge=1, le=60)
    # Optional: the "Open workoutIQ" button and a logo image in emails. Unset = text only, no links or images.
    app_public_url: str | None = None
    email_logo_url: str | None = None

    # Private object storage, S3 API only (ARCHITECTURE §11). Unset endpoint = AWS S3 in s3_region (D-1);
    # local dev and tests use MinIO on localhost (D-12). No keys = the host's role (prod on AWS).
    s3_endpoint_url: str | None = None
    s3_region: str = "ap-south-1"
    s3_access_key_id: str | None = None
    s3_secret_access_key: SecretStr | None = None
    s3_private_bucket: str = "wiq-private"

    # The AI coach (DECISIONS D-2: Groq through LangChain). The key never leaves the server. No key: staging
    # and prod answer 503 `coach_disabled`; dev and test use the labelled FakeAI (app/clients/ai.py).
    ai_api_key: SecretStr | None = None
    ai_model: str | None = None  # a Groq model id; .env.example has a suggestion

    # Google sign-in (DECISIONS D-7): a "Web application" OAuth client. Off until all three are set.
    google_client_id: str | None = None
    google_client_secret: SecretStr | None = None
    google_redirect_url: str | None = None  # this server's /api/v1/auth/google/callback, as listed at Google

    # Store purchases (DECISIONS D-4). Unset store = its purchases can't be checked (503 `store_unavailable`);
    # nothing is ever granted without the store's server. Product ids map subscription.json price ids
    # (`monthly`, `yearly`) to the store's product ids; `make seed` writes them to subscription_products.
    play_package_name: str | None = None
    play_service_account_json: SecretStr | None = None  # the key file of a service account with Play access
    play_push_audience: str | None = None  # the audience set on the Pub/Sub push subscription
    play_push_service_account: str | None = None  # the service account email Pub/Sub signs pushes with
    play_product_ids: dict[str, str] = {}
    appstore_bundle_id: str | None = None
    appstore_app_apple_id: int | None = None  # needed for production
    appstore_environment: Literal["sandbox", "production"] = "sandbox"
    appstore_issuer_id: str | None = None
    appstore_key_id: str | None = None
    appstore_private_key: SecretStr | None = None  # the In-App Purchase key (.p8 contents)
    appstore_product_ids: dict[str, str] = {}

    # The video encoder's own container (no network, no secrets; ARCHITECTURE §11a step 8). Unset = ffmpeg
    # runs inside the video worker (dev, test); staging and prod refuse that.
    video_encoder_url: str | None = None
    # Where queued jobs run (ARCHITECTURE §10.2): "worker" = the arq worker processes; "inline" = arq workers
    # inside the API process, for a host that runs only a web app (FastAPI Cloud, decided 2026-12-18). A
    # deployment setting, not a product one.
    jobs_mode: Literal["worker", "inline"] = "worker"
    # Inline only: the outside scheduler's key for POST /api/v1/internal/cron/{job}. Unset = no such route.
    cron_secret: SecretStr | None = None

    @model_validator(mode="after")
    def check_jwt_kids_unique(self) -> Self:
        kids = [key.kid for key in self.jwt_keys]
        if len(kids) != len(set(kids)):
            raise ValueError("JWT_KEYS: every kid must be unique")
        return self

    @model_validator(mode="after")
    def refuse_dev_rules_on_a_remote_database(self) -> Self:
        # dev/test allow placeholder secrets and the console email, so they may only touch a local database.
        host = urlsplit(self.database_url).hostname
        if self.env in ("dev", "test") and host not in LOCAL_HOSTS:
            raise ValueError(f"ENV={self.env} only runs against a local DATABASE_URL, not host {host!r}")
        return self

    @model_validator(mode="after")
    def refuse_placeholders_online(self) -> Self:
        # Staging is on the internet too, so it gets the same rules as prod.
        if self.env not in ("staging", "prod"):
            return self
        secrets = {f"JWT_KEYS[{key.kid}]": key.secret for key in self.jwt_keys}
        secrets |= {"OTP_PEPPER": self.otp_pepper, "LOG_HASH_SALT": self.log_hash_salt}
        if self.jobs_mode == "inline" or self.cron_secret:
            # Inline, without it the nightly purge (a legal duty, D-9) and the subscription checks never run.
            secrets["CRON_SECRET"] = self.cron_secret.get_secret_value() if self.cron_secret else ""
        for name, value in secrets.items():
            if is_placeholder(value) or len(value.encode()) < MIN_SECRET_BYTES:
                raise ValueError(
                    f"{name} is a placeholder or shorter than {MIN_SECRET_BYTES} bytes; "
                    f"set a real secret before starting with ENV={self.env}"
                )
        # A connection URL's password counts as a secret too.
        for name, url in (
            ("DATABASE_URL", self.database_url),
            ("REDIS_URL", self.redis_url),
            ("CACHE_REDIS_URL", self.cache_redis_url),
        ):
            if is_placeholder(urlsplit(url).password or ""):
                raise ValueError(f"{name} has a placeholder password; set it before ENV={self.env}")
        # The database is reached over the internet (Supabase): never in plain text. Redis may be plain
        # redis:// (accepted risk, user decision 2026-12-27).
        if not self.database_tls_on:
            raise ValueError(
                f"DATABASE_URL needs ?ssl=require (or DATABASE_SSL_ROOT_CERT: verify-full); ENV={self.env}"
            )
        # The cache evicts keys when full (allkeys-lru, instance-wide): on the same server it would also
        # evict sign-in blocks, rate limits and queued jobs.
        # if redis_server(self.redis_url) == redis_server(self.cache_redis_url):
        #     raise ValueError(
        #         f"REDIS_URL and CACHE_REDIS_URL are the same Redis server; ENV={self.env} needs a separate "
        #         "Redis for the cache"
        #     )
        # The admin's cookies are `__Host-` (Secure) and CORS trusts this one origin: never plain http.
        if not self.admin_origin.startswith("https://"):
            raise ValueError(f"ADMIN_ORIGIN must be an https:// origin with ENV={self.env}")
        # A wildcard or a local name would answer requests meant for any other host (Host header attacks).
        if any("*" in host or host.lower() in LOCAL_HOSTS for host in self.allowed_hosts):
            raise ValueError(f"ALLOWED_HOSTS has * or a local name; ENV={self.env} needs the API domain")
        if "*" in self.forwarded_allow_ips:
            raise ValueError(
                f"FORWARDED_ALLOW_IPS=* trusts any client's X-Forwarded-For; ENV={self.env} "
                "needs the load balancer's subnets"
            )
        if self.email_backend == "console":
            raise ValueError(f"EMAIL_BACKEND=console prints codes; ENV={self.env} needs EMAIL_BACKEND=smtp")
        if self.smtp_security == "none":
            raise ValueError(f"SMTP_SECURITY=none sends in plain text; ENV={self.env} needs starttls or tls")
        password = self.smtp_password.get_secret_value() if self.smtp_password else ""
        if any(is_placeholder(value) for value in (self.smtp_username or "", password)):
            raise ValueError(f"SMTP_USERNAME or SMTP_PASSWORD is a placeholder; set it before ENV={self.env}")
        s3_secret = self.s3_secret_access_key.get_secret_value() if self.s3_secret_access_key else ""
        if any(is_placeholder(value) for value in (self.s3_access_key_id or "", s3_secret)):
            raise ValueError(
                f"S3_ACCESS_KEY_ID or S3_SECRET_ACCESS_KEY is a placeholder; set it before ENV={self.env}"
            )
        # Debug lines of the AI and HTTP libraries can hold a coach prompt (a person's goals and questions).
        if self.log_level == "debug":
            raise ValueError(f"LOG_LEVEL=debug can log personal data; ENV={self.env} needs info or higher")
        # The admin can switch the coach on at any time, so a placeholder key is refused up front.
        if self.ai_api_key and is_placeholder(self.ai_api_key.get_secret_value()):
            raise ValueError(f"AI_API_KEY is a placeholder; set it (or leave it unset) before ENV={self.env}")
        google_secret = self.google_client_secret.get_secret_value() if self.google_client_secret else ""
        google_values = (self.google_client_id, google_secret, self.google_redirect_url)
        if any(is_placeholder(value or "") for value in google_values):
            raise ValueError(f"a GOOGLE_* setting is a placeholder; set or unset it before ENV={self.env}")
        store_values = [*self.play_settings, *self.appstore_settings]
        store_values += [*self.play_product_ids.values(), *self.appstore_product_ids.values()]
        if any(is_placeholder(value) for value in store_values):
            raise ValueError(f"a PLAY_* or APPSTORE_* setting is a placeholder; set it before ENV={self.env}")
        # The live server must ask Apple's production servers about real purchases. It also checks sandbox
        # (test) purchases for App Review, but those give Premium only to the accounts the admin lists
        # (ConfigKey.SANDBOX_PURCHASE_ACCOUNTS); set to sandbox, it would see test purchases only.
        if self.env == "prod" and self.appstore_bundle_id and self.appstore_environment == "sandbox":
            raise ValueError("APPSTORE_ENVIRONMENT=sandbox; ENV=prod needs production")
        return self

    @property
    def database_tls_on(self) -> bool:
        ssl_mode = parse_qs(urlsplit(self.database_url).query).get("ssl", [""])[0]
        return self.database_ssl_root_cert is not None or ssl_mode in ENCRYPTED_DB_MODES

    @property
    def video_uploads_on(self) -> bool:
        """Videos are checked in the encoder's own container. Without one, only dev and test run ffmpeg inside
        the worker; staging and prod (and inline jobs: the API has no ffmpeg) refuse video uploads instead of
        refusing to start (user, 2026-12-18: VIDEO_ENCODER_URL is not required in prod)."""
        if self.video_encoder_url:
            return True
        return self.jobs_mode == "worker" and self.env in ("dev", "test")

    @property
    def play_settings(self) -> tuple[str, ...]:
        """Google Play: all four or none ("" = unset)."""
        key = self.play_service_account_json
        return (
            self.play_package_name or "",
            key.get_secret_value() if key else "",
            self.play_push_audience or "",
            self.play_push_service_account or "",
        )

    @property
    def appstore_settings(self) -> tuple[str, ...]:
        """App Store: all four or none ("" = unset)."""
        key = self.appstore_private_key
        return (
            self.appstore_bundle_id or "",
            self.appstore_issuer_id or "",
            self.appstore_key_id or "",
            key.get_secret_value() if key else "",
        )

    @model_validator(mode="after")
    def check_store_settings(self) -> Self:
        # Half a store set up would fail on the first purchase; say so at startup instead.
        if any(self.play_settings) and not all(self.play_settings):
            raise ValueError(
                "PLAY_PACKAGE_NAME, PLAY_SERVICE_ACCOUNT_JSON, PLAY_PUSH_AUDIENCE and "
                "PLAY_PUSH_SERVICE_ACCOUNT are set together or not at all"
            )
        if any(self.appstore_settings) and not all(self.appstore_settings):
            raise ValueError(
                "APPSTORE_BUNDLE_ID, APPSTORE_ISSUER_ID, APPSTORE_KEY_ID and APPSTORE_PRIVATE_KEY are set "
                "together or not at all"
            )
        apple_production = self.appstore_bundle_id and self.appstore_environment == "production"
        if apple_production and not self.appstore_app_apple_id:
            raise ValueError("APPSTORE_ENVIRONMENT=production needs APPSTORE_APP_APPLE_ID")
        return self

    @field_validator("database_ssl_root_cert", mode="before")
    @classmethod
    def from_backend_dir(cls, path: str | Path | None) -> Path | None:
        # certs/… means the backend folder's, wherever the server or alembic is started from.
        return BACKEND_DIR / path if path else None

    @field_validator("app_public_url", "email_logo_url")
    @classmethod
    def must_be_https(cls, url: str | None) -> str | None:
        if url and not url.startswith("https://"):
            raise ValueError("must be a full https:// URL")
        return url or None

    @model_validator(mode="after")
    def check_smtp_settings(self) -> Self:
        if self.email_backend != "smtp":
            return self
        if not self.smtp_host or not self.smtp_from:
            raise ValueError("EMAIL_BACKEND=smtp needs SMTP_HOST and SMTP_FROM")
        # An empty value counts as missing: SMTP_PASSWORD= with a username would log in with no password.
        password = self.smtp_password.get_secret_value() if self.smtp_password else ""
        if bool(self.smtp_username) != bool(password):
            raise ValueError("SMTP_USERNAME and SMTP_PASSWORD are set together or not at all")
        if self.smtp_security == "tls" and self.smtp_port == 587:
            # 587 is the STARTTLS port; implicit TLS there just hangs until the timeout.
            raise ValueError("SMTP_SECURITY=tls uses port 465 (SMTP_PORT=465); port 587 is for starttls")
        return self

    @model_validator(mode="after")
    def check_ai_settings(self) -> Self:
        if self.ai_api_key and not self.ai_model:
            raise ValueError("AI_API_KEY needs AI_MODEL")
        # Coach chats go to the AI provider only (ARCHITECTURE §18). These libraries read the process
        # environment, not this class, so that is what is checked.
        tracing = [name for name, value in os.environ.items() if TRACING_ENV.match(name) and value]
        if tracing:
            raise ValueError(f"{', '.join(tracing)} would send coach chats to LangSmith; unset it")
        if os.environ.get("GROQ_LOG"):
            raise ValueError("GROQ_LOG makes the Groq client log requests, coach prompts included; unset it")
        return self

    @model_validator(mode="after")
    def check_s3_keys(self) -> Self:
        # One without the other would sign with half a credential; neither = the host's role.
        if bool(self.s3_access_key_id) != bool(self.s3_secret_access_key):
            raise ValueError("S3_ACCESS_KEY_ID and S3_SECRET_ACCESS_KEY are set together or not at all")
        return self

    @property
    def signing_key(self) -> JwtKey:
        return self.jwt_keys[0]

    @property
    def token_issuer(self) -> str:
        # Per environment, so a staging token is refused by prod even if the keys were ever shared.
        return f"workoutiq-{self.env}"


@lru_cache
def get_settings() -> Settings:
    return Settings()
