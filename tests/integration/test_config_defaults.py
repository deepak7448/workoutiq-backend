"""Every ConfigKey has a row, seeded with the code's default; admin values are never overwritten (user
decision 2026-12-10)."""

import json
from typing import Any

import pytest
from sqlalchemy import text

from app.core.config import Settings
from app.models.configuration import ConfigKey
from app.schemas.meta import CONFIG_DEFAULTS, CONFIG_RULES, EDITABLE_KEYS
from app.services.meta import ensure_config_defaults
from tests.conftest import Api, running_app
from tests.contract.test_admin_api_contract import drift
from tests.helpers import save_config

pytestmark = pytest.mark.integration


async def rows(api: Api) -> dict[str, tuple[Any, Any, Any]]:
    async with api.app.state.engine.connect() as conn:
        result = await conn.execute(text("SELECT key, value, updated_by, updated_at FROM configuration"))
        return {key: (value, updated_by, updated_at) for key, value, updated_by, updated_at in result}


async def seed_defaults(api: Api) -> None:
    async with api.app.state.engine.begin() as conn:
        await ensure_config_defaults(conn)


async def test_every_key_gets_its_default_row(api: Api) -> None:
    await seed_defaults(api)

    found = await rows(api)

    assert set(found) == set(ConfigKey)
    for key in ConfigKey:
        if key != ConfigKey.CATALOG_VERSION:  # the catalogue seed has already counted it up
            assert found[key][0] == CONFIG_DEFAULTS[key], key
            assert found[key][1] is None  # updated_by: seeded, not an admin


async def test_seeding_twice_changes_nothing(api: Api) -> None:
    await seed_defaults(api)
    before = await rows(api)

    await seed_defaults(api)

    assert await rows(api) == before


async def test_an_admin_value_survives_a_reseed_and_a_restart(api: Api, settings: Settings) -> None:
    await save_config(api, ConfigKey.COACH_ENABLED, False)

    await seed_defaults(api)
    async with running_app(settings):
        pass

    assert (await rows(api))[ConfigKey.COACH_ENABLED][0] is False


async def test_a_deleted_row_comes_back_on_the_next_start(api: Api, settings: Settings) -> None:
    await seed_defaults(api)
    async with api.app.state.engine.begin() as conn:
        await conn.execute(text("DELETE FROM configuration WHERE key = 'limits'"))

    async with running_app(settings):
        pass

    assert (await rows(api))[ConfigKey.LIMITS][0] == CONFIG_DEFAULTS[ConfigKey.LIMITS]


def code_mirror() -> dict[str, Any]:
    """What admin_demo.json `app_config` must repeat: each editable key's default and every rule."""
    return {key.value: CONFIG_DEFAULTS[key] for key in EDITABLE_KEYS} | CONFIG_RULES


@drift(
    "content-curator",
    "DECISIONS D-22: admin_demo.json app_config.uploads and limits_ranges.uploads still have glb_max_mb",
)
def test_admin_demo_repeats_the_code_defaults_and_rules(settings: Settings) -> None:
    """admin_demo.json `app_config` is only the admin's demo mode. If this fails, the code is right: ask
    content-curator to update the file (and the admin re-syncs)."""
    app_config = json.loads((settings.seed_data_dir / "admin_demo.json").read_text())["app_config"]

    for name, value in code_mirror().items():
        assert app_config.get(name) == value, name
