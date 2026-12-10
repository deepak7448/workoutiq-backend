import pytest

from app.models.configuration import ConfigKey
from app.schemas.meta import CONFIG_DEFAULTS
from tests.conftest import Api
from tests.helpers import save_config

pytestmark = pytest.mark.integration


async def test_app_config_defaults_come_from_the_code(api: Api) -> None:
    response = await api.client.get("/api/v1/meta/app-config")

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "public, max-age=60"
    body = response.json()
    assert body["coach_enabled"] == CONFIG_DEFAULTS[ConfigKey.COACH_ENABLED]
    assert body["min_app_version"] == CONFIG_DEFAULTS[ConfigKey.MIN_APP_VERSION]
    assert body["grievance_contact"] is None
    # The phone checks a workout against these before saving it; the daily caps and email names stay private.
    assert body["limits"] == {"workout": CONFIG_DEFAULTS[ConfigKey.LIMITS]["workout"]}  # type: ignore[call-overload,index]
    assert "client_names" not in body
    # The phone needs these to check a photo and gate the progress ranges before calling.
    assert body["plans"] == CONFIG_DEFAULTS[ConfigKey.PLANS]
    assert body["uploads"] == {"photo_max_mb": 10, "max_photos_total": 1000, "new_photos": 20}


async def test_saved_config_wins(api: Api) -> None:
    await save_config(api, ConfigKey.COACH_ENABLED, False)
    await save_config(api, ConfigKey.LIMITS, {"workout": {"max_kg": 500}, "daily": {"workouts": 20}})

    body = (await api.client.get("/api/v1/meta/app-config")).json()

    assert body["coach_enabled"] is False
    assert body["limits"]["workout"]["max_kg"] == 500
    assert body["limits"]["workout"]["max_reps"] == 3600
