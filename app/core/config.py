from functools import lru_cache
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# HS256 keys and HMAC peppers shorter than this are guessable (RFC 7518 §3.2).
MIN_SECRET_BYTES = 32
PLACEHOLDER_MARK = "change-me"
BACKEND_DIR = Path(__file__).resolve().parents[2]
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


class JwtKey(BaseModel):
    kid: str
    secret: str


class Settings(BaseSettings):
    """All configuration comes from env vars (or a local `.env`); there are no secrets in code."""

    # hide_input_in_errors: a startup error would otherwise print every setting, keys included.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    # No default: a server must say where it runs, so a forgotten ENV can't fall back to dev rules.
    env: Literal["dev", "test", "staging", "prod"]
    log_level: Literal["debug", "info", "warning", "error"] = "info"
    database_url: str
    redis_url: str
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
    # Only a console client exists until DECISIONS D-5 picks a provider; staging and prod refuse it.
    email_provider: Literal["console"] = "console"

    # Only the test suite reads these.
    test_database_url: str | None = None
    test_redis_url: str | None = None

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
            if PLACEHOLDER_MARK in value or len(value.encode()) < MIN_SECRET_BYTES:
                raise ValueError(
                    f"{name} is a placeholder or shorter than {MIN_SECRET_BYTES} bytes; "
                    f"set a real secret before starting with ENV={self.env}"
                )
        if self.email_provider == "console":
            raise ValueError(
                f"EMAIL_PROVIDER=console prints codes; ENV={self.env} needs a real provider (D-5)"
            )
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
