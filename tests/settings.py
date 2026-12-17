"""Where the tests run: their own local database and Redis DBs, never the app's. CI sets other addresses as
TEST_DATABASE_URL, TEST_REDIS_URL and TEST_CACHE_REDIS_URL in the environment; `.env` isn't read."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class SuiteSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TEST_", hide_input_in_errors=True)

    database_url: str = "postgresql+asyncpg://workoutiq:workoutiq@localhost:5432/workoutiq_test"
    redis_url: str = "redis://localhost:6379/2"
    cache_redis_url: str = "redis://localhost:6379/10"
    # A local MinIO for the one test that runs the photo flow against real S3 (skipped when unset).
    s3_endpoint_url: str | None = None
