"""The `configuration` table, its key CHECK, and the per-process cache of checked values."""

import asyncio
import uuid
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.models.configuration import ConfigKey, Configuration
from app.repositories import configuration
from app.services.meta import ConfigCache, MetaService
from tests.conftest import Api
from tests.helpers import save_config

pytestmark = pytest.mark.integration


async def test_an_unknown_key_is_refused_by_the_database(api: Api) -> None:
    async with api.db() as session:
        session.add(Configuration(key="old_flag", value=True))
        with pytest.raises(IntegrityError, match="ck_configuration_key"):
            await session.commit()


async def test_the_check_lists_exactly_the_config_keys(api: Api) -> None:
    async with api.db() as session:
        check = await session.scalar(
            text("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'ck_configuration_key'")
        )

    assert check is not None
    in_database = set(check.split("ARRAY[", 1)[1].split("]", 1)[0].replace("::text", "").split(", "))
    assert in_database == {f"'{key}'" for key in ConfigKey}


async def test_a_removed_keys_row_is_ignored_until_its_migration_runs(api: Api) -> None:
    """New code on the schema before the migration that drops the key (e.g. `admin_sign_in`, 0007)."""
    async with api.db() as session:
        await session.execute(text("ALTER TABLE configuration DROP CONSTRAINT ck_configuration_key"))
        session.add(Configuration(key="admin_sign_in", value={"remember_days": 30}))
        await session.flush()

        saved = await configuration.saved_values(session)
        await session.rollback()

    assert "admin_sign_in" not in saved


async def test_a_saved_change_shows_once_the_cache_expires(api: Api) -> None:
    now = [0.0]
    cache = ConfigCache(ttl_s=60, clock=lambda: now[0])
    async with api.db() as session:
        meta = MetaService(session, cache)
        assert (await meta.limits()).workout.max_kg == 1000

        await save_config(api, ConfigKey.LIMITS, {"workout": {"max_kg": 500}})
        now[0] = 59
        cached = (await meta.limits()).workout.max_kg
        now[0] = 60
        refreshed = (await meta.limits()).workout.max_kg

    assert (cached, refreshed) == (1000, 500)


@pytest.mark.parametrize(
    ("saved", "max_kg"),
    [
        ({"max_kg": 2000}, 1000),  # over the ceiling
        ({"max_kg": 99}, 1000),  # under the floor
        ({"max_kg": "heavy"}, 1000),
        ({"max_kg": 500, "max_planks": 3}, 500),  # an unknown key is ignored, the rest kept
    ],
)
async def test_a_bad_saved_limit_keeps_its_default_and_is_not_logged(
    api: Api, saved: dict[str, Any], max_kg: int, capsys: pytest.CaptureFixture[str]
) -> None:
    await save_config(api, ConfigKey.LIMITS, {"workout": saved})

    async with api.db() as session:
        limits = await MetaService(session, api.app.state.configuration).limits()

    assert limits.workout.max_kg == max_kg
    assert limits.workout.max_reps == 3600  # missing: the default
    assert limits.daily.workouts == 100
    logged = capsys.readouterr().out
    assert '"event": "configuration_invalid"' in logged
    assert '"key": "limits.workout"' in logged
    assert "2000" not in logged
    assert "heavy" not in logged


async def test_plans_saved_before_limits_enabled_existed_read_as_limits_off(api: Api) -> None:
    """An older database needs no migration and no edit; the rest of the saved value stays."""
    await save_config(api, ConfigKey.PLANS, {"free_routines": 5, "free_progress_ranges": ["week"]})

    plans = (await api.client.get("/api/v1/meta/app-config")).json()["plans"]

    assert plans == {"limits_enabled": False, "free_routines": 5, "free_progress_ranges": ["week"]}


async def test_a_bad_saved_flag_keeps_its_default(api: Api) -> None:
    await save_config(api, ConfigKey.COACH_ENABLED, "nope")

    response = await api.client.get("/api/v1/meta/app-config")

    assert response.status_code == 200
    assert response.json()["coach_enabled"] is True


@pytest.mark.parametrize("saved", ["everyone", ["not-a-user-id"], {"user_ids": []}])
async def test_a_bad_saved_sandbox_list_counts_for_no_one_on_the_live_server(api: Api, saved: Any) -> None:
    user_id = uuid.uuid4()
    await save_config(api, ConfigKey.SANDBOX_PURCHASE_ACCOUNTS, saved)
    api.app.state.configuration.live = True

    async with api.db() as session:
        counts = await MetaService(session, api.app.state.configuration).sandbox_purchases_count_for(user_id)

    assert counts is False


async def test_requests_at_the_end_of_the_minute_read_once(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    reads = 0
    real_read = configuration.saved_values

    async def counted(session: Any) -> Any:
        nonlocal reads
        reads += 1
        await asyncio.sleep(0.01)  # a read slow enough for the others to arrive while it runs
        return await real_read(session)

    monkeypatch.setattr(configuration, "saved_values", counted)
    cache = ConfigCache()
    async with api.db() as session:
        await asyncio.gather(*(cache.get(session) for _ in range(20)))

    assert reads == 1
