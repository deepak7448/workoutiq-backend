import json

import pytest

from app.models.auth import AppConfig
from tests.conftest import Api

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


async def test_saved_config_wins(api: Api) -> None:
    async with api.db() as db:
        db.add(AppConfig(key="coach_enabled", value=False))
        await db.commit()

    response = await api.client.get("/api/v1/meta/app-config")

    assert response.json()["coach_enabled"] is False
