import json

import pytest

from app.models.configuration import ConfigKey
from tests.conftest import Api
from tests.helpers import save_config

pytestmark = pytest.mark.integration


async def test_app_config_defaults_come_from_admin_demo(api: Api) -> None:
    admin_demo = json.loads((api.app.state.settings.seed_data_dir / "admin_demo.json").read_text())[
        "app_config"
    ]

    response = await api.client.get("/api/v1/meta/app-config")

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "public, max-age=60"
    body = response.json()
    assert body["coach_enabled"] == admin_demo["coach_enabled"]
    assert body["min_app_version"] == admin_demo["min_app_version"]
    assert body["grievance_contact"] is None
    # The phone checks a workout against these before saving it; the daily caps and email names stay private.
    assert body["limits"] == {"workout": admin_demo["limits"]["workout"]}
    assert "client_names" not in body


async def test_saved_config_wins(api: Api) -> None:
    await save_config(api, ConfigKey.COACH_ENABLED, False)
    await save_config(api, ConfigKey.LIMITS, {"workout": {"max_kg": 500}, "daily": {"workouts": 20}})

    body = (await api.client.get("/api/v1/meta/app-config")).json()

    assert body["coach_enabled"] is False
    assert body["limits"]["workout"]["max_kg"] == 500
    assert body["limits"]["workout"]["max_reps"] == 3600
