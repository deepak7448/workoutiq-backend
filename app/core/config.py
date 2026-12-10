from functools import lru_cache
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# HS256 keys and HMAC peppers shorter than this are guessable (RFC 7518 §3.2).
MIN_SECRET_BYTES = 32
PLACEHOLDER_MARK = "change-me"
BACKEND_DIR = Path(__file__).resolve().parents[2]
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


class JwtKey(BaseModel):
    kid: str
    secret: str


def is_placeholder(value: str) -> bool:
    return PLACEHOLDER_MARK in value.lower()  # "CHANGE-ME" too


class Settings(BaseSettings):
    """All configuration comes from env vars (or a local `.env`); there are no secrets in code."""

    # hide_input_in_errors: a startup error would otherwise print every setting, keys included.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    # No default: a server must say where it runs, so a forgotten ENV can't fall back to dev rules.
    env: Literal["dev", "test", "staging", "prod"]
    log_level: Literal["debug", "info", "warning", "error"] = "info"
    database_url: str
    redis_url: str
    # Catalogue response cache: a separate Redis DB (production: its own instance with maxmemory +
    # allkeys-lru), so evictions never touch sessions, rate limits or jobs (ARCHITECTURE §19).
    cache_redis_url: str
    # Seed files are read in place, never copied (DATA_MODEL §17).
    seed_data_dir: Path = BACKEND_DIR.parent / "fitzone-design" / "data"
    # Only `python -m app.seed --with-demo` reads it (dev and staging); never taken from demo.json.
    demo_password: str | None = None

    # The first key signs; every key verifies, so a new key can be put first and the old one dropped later.
    jwt_keys: list[JwtKey] = Field(min_length=1)
    access_token_ttl_s: int = 900
    refresh_token_ttl_days: int = 30
    # HMAC key for sign-up and reset codes; the database never holds a code it could give back.
    otp_pepper: str
    # Salt for hashing user ids in logs.
    log_hash_salt: str
    admin_origin: str = "http://localhost:3000"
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

    # Only the test suite reads these.
    test_database_url: str | None = None
    test_redis_url: str | None = None
    test_cache_redis_url: str | None = None
    # A local MinIO for the one test that runs the photo flow against real S3 (skipped when unset).
    test_s3_endpoint_url: str | None = None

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
        for name, value in secrets.items():
            if is_placeholder(value) or len(value.encode()) < MIN_SECRET_BYTES:
                raise ValueError(
                    f"{name} is a placeholder or shorter than {MIN_SECRET_BYTES} bytes; "
                    f"set a real secret before starting with ENV={self.env}"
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
        return self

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
