"""After a restore (scripts/after_restore.py, docs/runbooks/restore.md): an account deleted on the live
database after the backup was taken is closed again and purged before anyone can use it, everyone is signed
out, every account takes its email, verification, password hash, status, sign-in links and privacy switches
from the live database, staff accounts their role, and every phone is told to send its data again."""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.config import Settings
from app.core.security import hash_password
from app.db.session import create_engine
from app.models.activity import ActivityDailySummary, ActivityGoal, ConnectedHealthSource
from app.models.auth import AuthIdentity, Profile, RefreshToken, User, UserConsent, UserRole, UserSettings
from app.models.catalogue import MuscleGroup
from app.models.configuration import ConfigKey, Configuration
from app.models.imports import HeartRateSummary, ImportedWorkout
from app.models.privacy import DeletionLog
from app.models.workouts import UserWorkout
from app.repositories.admin_content import bump_catalog_version
from app.services.retention import retry_purges
from app.services.users import SWITCHES
from scripts import after_restore
from scripts.after_restore import close_again, live_url, lock_down, restore_steps
from scripts.restore_from_live import (
    SAVED_BY_SWITCH,
    LiveAccount,
    live_accounts,
    match_live_accounts,
    match_live_roles,
    read_live,
)
from tests.conftest import Api
from tests.helpers import (
    activity_ready,
    bearer,
    connect_health,
    day_total,
    login,
    put_heart_rate,
    put_import,
    put_workout,
    save_activity_to_account,
    save_heart_rate_to_account,
    sign_up,
    signed_in,
    sync_activity,
    workout_body,
)
from tests.integration.test_account_deletion import rows_holding
from tests.integration.test_export import log_everything

pytestmark = pytest.mark.integration


async def test_an_account_deleted_after_the_backup_is_closed_and_purged_again(catalog_api: Api) -> None:
    api = catalog_api  # log_everything logs workouts, which need the catalogue
    # The restored copy: both accounts are back, as they were when the backup was taken.
    asha_body = await sign_up(api, "asha@example.com")
    asha, asha_id = bearer(asha_body["tokens"]), uuid.UUID(asha_body["user"]["id"])
    ravi = bearer((await sign_up(api, "ravi@example.com"))["tokens"])
    for headers, name in ((asha, "Asha"), (ravi, "Ravi")):
        await log_everything(api, headers, name)
    # The live database's list: Asha deleted her account after the backup.
    saved = [(asha_id, datetime.now(UTC) - timedelta(days=2))]

    async with api.db() as session:
        to_purge = await close_again(session, saved)

    assert to_purge == 1
    assert (await login(api.client, "asha@example.com")).status_code == 401
    refreshed = await api.client.post(
        "/api/v1/auth/refresh", json={"refresh_token": asha_body["tokens"]["refresh_token"]}
    )
    assert refreshed.status_code == 401

    async with api.db() as session:
        assert await retry_purges(session, api.storage, api.app.state.redis, retry_after=timedelta(0)) == (
            1,
            0,
        )
        log = await session.scalar(select(DeletionLog))
    assert await rows_holding(api, asha_id) == {}
    assert log is not None
    assert log.purged_at is not None
    assert (await api.client.get("/api/v1/workouts", headers=ravi)).json()["items"]  # Ravi's are untouched


async def test_running_it_again_changes_nothing(api: Api) -> None:
    body = await sign_up(api, "asha@example.com")
    saved = [(uuid.UUID(body["user"]["id"]), datetime.now(UTC))]
    async with api.db() as session:
        await close_again(session, saved)
        await retry_purges(session, api.storage, api.app.state.redis, retry_after=timedelta(0))

        assert await close_again(session, saved) == 0


async def staff(api: Api, email: str, role: str) -> uuid.UUID:
    user_id = uuid.UUID((await sign_up(api, email))["user"]["id"])
    async with api.db() as session:
        session.add(UserRole(user_id=user_id, role=role))
        await session.commit()
    return user_id


async def as_live(*accounts: LiveAccount) -> AsyncIterator[list[LiveAccount]]:
    """What `live_accounts` streams from the live database, for these accounts."""
    yield list(accounts)


def live(user: User, **changes: Any) -> LiveAccount:
    """The live database's row for this account of the copy, with these changes (and no sign-in links)."""
    row = {
        "email": user.email,
        "email_verified_at": user.email_verified_at,
        "password_hash": user.password_hash,
        "status": user.status,
        "link_ids": [],
    } | changes
    return (
        user.id,
        row["email"],
        row["email_verified_at"],
        row["password_hash"],
        row["status"],
        row["link_ids"],
    )


async def copy_accounts(api: Api) -> dict[str, User]:
    async with api.db() as session:
        return {user.email: user for user in await session.scalars(select(User))}


async def emails(api: Api) -> dict[uuid.UUID, str]:
    async with api.db() as session:
        return dict((await session.execute(select(User.id, User.email))).all())


async def test_accounts_take_their_live_password_and_status(api: Api) -> None:
    """User decision 2026-12-12: a password changed or an account suspended after the backup stays so, for
    every account, not only staff."""
    for email in ("changed@example.com", "suspended@example.com", "same@example.com"):
        await sign_up(api, email)
    accounts = await copy_accounts(api)
    live_rows = as_live(
        live(accounts["changed@example.com"], password_hash=await hash_password("a-newer-password-1")),
        live(accounts["suspended@example.com"], status="suspended"),
        live(accounts["same@example.com"]),
        (uuid.uuid4(), "new@example.com", None, None, "active", []),  # signed up after the backup: not added
    )

    async with api.db() as session:
        assert await match_live_accounts(session, live_rows) == (2, 0)
        await session.commit()

    assert (await login(api.client, "changed@example.com")).status_code == 401
    assert (await login(api.client, "changed@example.com", "a-newer-password-1")).status_code == 200
    assert (await login(api.client, "suspended@example.com")).status_code == 403
    assert (await login(api.client, "same@example.com")).status_code == 200
    async with api.db() as session:
        assert await session.scalar(select(func.count()).select_from(User)) == 3


async def test_staff_take_their_live_role(api: Api) -> None:
    removed = await staff(api, "removed@example.com", "admin")
    changed = await staff(api, "changed@example.com", "admin")
    kept = await staff(api, "kept@example.com", "support")
    gone = await staff(api, "gone@example.com", "content_editor")  # purged from the live database since
    live = {
        changed: "content_editor",
        kept: "support",
        uuid.uuid4(): "admin",  # made staff after the backup: not granted here
    }

    async with api.db() as session:
        changes, not_staff_here = await match_live_roles(session, live)
        await session.commit()
        roles = dict((await session.execute(select(UserRole.user_id, UserRole.role))).all())

    assert roles == {changed: "content_editor", kept: "support"}
    assert removed not in roles
    assert gone not in roles
    assert len(changes) == 3
    assert not_staff_here == 1


async def test_without_a_live_database_everyone_is_still_signed_out(api: Api) -> None:
    admin = await staff(api, "admin@example.com", "admin")
    phone = await sign_up(api, "asha@example.com")

    async with api.db() as session:
        await lock_down(session, None, {})

    async with api.db() as session:
        assert await session.scalar(select(func.count()).select_from(RefreshToken)) == 0
        assert await session.scalar(select(UserRole.role).where(UserRole.user_id == admin)) == "admin"
    refreshed = await api.client.post(
        "/api/v1/auth/refresh", json={"refresh_token": phone["tokens"]["refresh_token"]}
    )
    assert refreshed.status_code == 401


async def test_the_live_database_is_read_and_matched(api: Api, settings: Settings) -> None:
    """The whole live path, with the test database as both copy and live one: nothing differs, so nothing
    but the sessions changes."""
    admin = await staff(api, "admin@example.com", "admin")
    await sign_up(api, "asha@example.com")
    closed_at = datetime.now(UTC)
    async with api.db() as session:
        session.add(DeletionLog(user_id=uuid.uuid4(), requested_at=closed_at))
        await session.commit()
    engine = create_engine(settings.database_url)

    async with engine.connect() as live, api.db() as session:
        deletions, roles = await read_live(live)
        streamed = [account async for batch in live_accounts(live) for account in batch]
        await lock_down(session, live_accounts(live), roles)
    await engine.dispose()

    assert [at for _, at in deletions] == [closed_at]
    assert roles == {admin: "admin"}
    assert {account[1] for account in streamed} == {"admin@example.com", "asha@example.com"}
    async with api.db() as session:
        assert await session.scalar(select(func.count()).select_from(RefreshToken)) == 0
        assert await session.scalar(select(UserRole.role).where(UserRole.user_id == admin)) == "admin"


async def test_two_accounts_that_swapped_emails_both_follow_live(api: Api) -> None:
    """Each change is written under a placeholder first: a swap (even across batches) can't hit the unique
    email."""
    for email in ("asha@example.com", "ravi@example.com", "mina@example.com"):
        await sign_up(api, email)
    accounts = await copy_accounts(api)
    asha, ravi, mina = (accounts[f"{name}@example.com"] for name in ("asha", "ravi", "mina"))

    async def swapped() -> AsyncIterator[list[LiveAccount]]:
        yield [live(asha, email="ravi@example.com"), live(mina, email="MINA@example.com")]
        yield [live(ravi, email="asha@example.com")]

    async with api.db() as session:
        assert await match_live_accounts(session, swapped()) == (3, 0)
        await session.commit()

    assert await emails(api) == {
        asha.id: "ravi@example.com",
        ravi.id: "asha@example.com",
        mina.id: "MINA@example.com",
    }


async def test_sessions_stay_ended_when_matching_to_live_fails(api: Api) -> None:
    for email in ("asha@example.com", "ravi@example.com"):
        await sign_up(api, email)
    accounts = await copy_accounts(api)
    asha, ravi = accounts["asha@example.com"], accounts["ravi@example.com"]

    async def broken_after_a_swap() -> AsyncIterator[list[LiveAccount]]:
        yield [live(asha, email="ravi@example.com"), live(ravi, email="asha@example.com")]
        raise ConnectionError("the live database went away")

    async with api.db() as session:
        with pytest.raises(ConnectionError):
            await lock_down(session, broken_after_a_swap(), {})

    async with api.db() as session:
        assert await session.scalar(select(func.count()).select_from(RefreshToken)) == 0
    assert await emails(api) == {asha.id: "asha@example.com", ravi.id: "ravi@example.com"}  # rolled back


async def test_accounts_take_their_live_verification_and_lose_links_gone_from_live(api: Api) -> None:
    await sign_up(api, "asha@example.com")
    asha = (await copy_accounts(api))["asha@example.com"]
    kept, removed = uuid.uuid4(), uuid.uuid4()
    async with api.db() as session:
        session.add_all(
            [
                AuthIdentity(id=kept, user_id=asha.id, provider="google", subject="g-1"),
                AuthIdentity(id=removed, user_id=asha.id, provider="apple", subject="a-1"),
            ]
        )
        await session.commit()
    # On the live database Asha's email is unverified again, Apple was unlinked and a new link was added.
    live_rows = as_live(live(asha, email_verified_at=None, link_ids=[kept, uuid.uuid4()]))

    async with api.db() as session:
        assert await match_live_accounts(session, live_rows) == (1, 1)
        await session.commit()

    async with api.db() as session:
        assert await session.scalar(select(User.email_verified_at).where(User.id == asha.id)) is None
        assert list(await session.scalars(select(AuthIdentity.id))) == [kept]


# --- phones send their data again, and the privacy switches ---


async def log_in(api: Api, email: str = "asha@example.com") -> tuple[dict[str, str], dict[str, Any]]:
    """Headers and the `Me` of the log-in's answer."""
    answer = (await login(api.client, email)).json()
    return bearer(answer["tokens"]), answer["user"]


@asynccontextmanager
async def live_as_of_now(settings: Settings) -> AsyncIterator[AsyncConnection]:
    """A live database in the state of this moment: one transaction that keeps seeing it. What the test
    changes afterwards is the restored copy."""
    engine = create_engine(settings.database_url)
    async with engine.connect() as live:
        await live.execution_options(isolation_level="REPEATABLE READ")
        await live.execute(select(func.count()).select_from(User))
        yield live
    await engine.dispose()


async def set_switches(api: Api, headers: dict[str, str], **changes: bool) -> None:
    """Switches the person (or, after `live_as_of_now`, the copy) has."""
    response = await api.client.put("/api/v1/me/settings", json=changes, headers=headers)
    assert response.status_code == 200, response.text


async def rows(api: Api, model: Any) -> int:
    async with api.db() as session:
        return await session.scalar(select(func.count()).select_from(model)) or 0


async def test_a_restore_is_told_to_every_phone_after_its_log_in(api: Api, settings: Settings) -> None:
    before = (await sign_up(api, "asha@example.com"))["user"]
    async with live_as_of_now(settings) as live, api.db() as session:
        await restore_steps(session, live)
    headers, at_log_in = await log_in(api)
    me = (await api.client.get("/api/v1/me", headers=headers)).json()
    after_restore = (await sign_up(api, "ravi@example.com"))["user"]

    assert before["restored_at"] is None
    assert at_log_in["restored_at"] is not None
    assert me["restored_at"] == at_log_in["restored_at"]
    assert after_restore["restored_at"] is None  # a new account lacks nothing


async def test_a_second_restore_gives_a_new_value(api: Api, settings: Settings) -> None:
    await sign_up(api, "asha@example.com")
    async with api.db() as session:
        await restore_steps(session, None)
    _, first = await log_in(api)

    # The next backup holds the first restore's value and a session, and so does the live database.
    async with live_as_of_now(settings) as live, api.db() as session:
        await restore_steps(session, live)
    _, second = await log_in(api)

    assert second["restored_at"] > first["restored_at"]


@pytest.mark.parametrize("with_live", [True, False])
async def test_it_runs_again_until_people_have_signed_in(
    api: Api, settings: Settings, with_live: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    await sign_up(api, "asha@example.com")
    async with live_as_of_now(settings) as live, api.db() as session:
        source = live if with_live else None
        await restore_steps(session, source)
        await restore_steps(session, source)  # e.g. after a failed purge: nobody has seen the first value
        headers, at_log_in = await log_in(api)
        await save_heart_rate_to_account(api.client, headers)

        with pytest.raises(SystemExit, match="already run") as refused:
            await restore_steps(session, source)
        assert ("NEW_RESTORE=1" in str(refused.value)) is not with_live
        me = (await api.client.get("/api/v1/me", headers=headers)).json()
        assert me["restored_at"] == at_log_in["restored_at"]
        assert me["settings"]["hr_to_account"] is True

        monkeypatch.setenv("NEW_RESTORE", "1")  # for a newer restore, which a live database shows by itself
        if with_live:
            with pytest.raises(SystemExit):
                await restore_steps(session, source)
        else:
            await restore_steps(session, source)
    assert await rows(api, RefreshToken) == (1 if with_live else 0)


async def with_health_data(api: Api, email: str) -> dict[str, str]:
    headers = await activity_ready(api, email)
    await save_heart_rate_to_account(api.client, headers)
    await put_heart_rate(api.client, headers, "imported", "health_connect:hc-1")
    await sync_activity(api.client, headers, [day_total("2026-12-03", "steps", 8000, "count")])
    return headers


async def test_switches_turned_off_since_the_backup_stay_off_and_take_their_data(
    api: Api, settings: Settings
) -> None:
    asha = await signed_in(api)
    await with_health_data(api, "ravi@example.com")  # on since before the backup: keeps everything
    await set_switches(api, asha, hr_to_account=True, activity_to_account=True)
    await set_switches(api, asha, hr_to_account=False, activity_to_account=False)
    async with live_as_of_now(settings) as live:
        live_consents = {(row.id, row.withdrawn_at) for row in await live.execute(select(UserConsent))}
        # The copy: Asha's switches are still on, with their data.
        await set_switches(api, asha, hr_to_account=True, activity_to_account=True)
        await put_heart_rate(api.client, asha, "imported", "health_connect:hc-1")
        await api.client.put(
            "/api/v1/health-connections/health_connect", json={"granted_types": ["steps_read"]}, headers=asha
        )
        await sync_activity(api.client, asha, [day_total("2026-12-03", "steps", 8000, "count")])
        assert (await rows(api, HeartRateSummary), await rows(api, ActivityDailySummary)) == (2, 2)

        async with api.db() as session:
            await restore_steps(session, live)

    _, me = await log_in(api)
    _, ravis = await log_in(api, "ravi@example.com")
    assert (me["settings"]["hr_to_account"], me["settings"]["activity_to_account"]) == (False, False)
    assert (ravis["settings"]["hr_to_account"], ravis["settings"]["activity_to_account"]) == (True, True)
    assert (await rows(api, HeartRateSummary), await rows(api, ActivityDailySummary)) == (1, 1)
    async with api.db() as session:
        assert {(row.id, row.withdrawn_at) for row in await session.scalars(select(UserConsent))} == (
            live_consents
        )


async def test_a_switch_turned_off_and_on_again_since_the_backup_loses_what_off_had_deleted(
    api: Api, settings: Settings
) -> None:
    headers = await signed_in(api)
    await save_heart_rate_to_account(api.client, headers)
    async with live_as_of_now(settings) as live:
        # The copy: on since an earlier time, with a summary that the off in between had deleted.
        await put_heart_rate(api.client, headers, "imported", "health_connect:hc-1")
        async with api.db() as session:
            row = await session.scalar(select(UserSettings))
            assert row
            row.hr_to_account_changed_at = datetime.now(UTC) - timedelta(days=5)
            await session.commit()
        async with api.db() as session:
            await restore_steps(session, live)

    _, me = await log_in(api)
    assert me["settings"]["hr_to_account"] is True
    assert await rows(api, HeartRateSummary) == 0


async def test_a_switch_turned_on_since_the_backup_is_on_with_its_consent(
    api: Api, settings: Settings
) -> None:
    headers = await signed_in(api)
    await save_activity_to_account(api.client, headers)
    await save_activity_to_account(api.client, await signed_in(api, "new@example.com"))
    async with live_as_of_now(settings) as live:
        async with api.db() as session:  # the copy: never used, no consent, and one account fewer
            await session.execute(delete(User).where(User.email == "new@example.com"))
            row = await session.scalar(select(UserSettings))
            assert row
            row.activity_to_account, row.activity_to_account_changed_at = False, None
            await session.execute(delete(UserConsent).where(UserConsent.kind == "activity"))
            await session.commit()
        async with api.db() as session:
            await restore_steps(session, live)

    _, me = await log_in(api)
    assert me["settings"]["activity_to_account"] is True
    async with api.db() as session:
        consent = await session.scalar(select(UserConsent).where(UserConsent.kind == "activity"))
    assert consent
    assert consent.withdrawn_at is None


async def test_without_a_live_database_every_switch_goes_off_with_its_data(api: Api) -> None:
    headers = await with_health_data(api, "asha@example.com")
    await put_import(api.client, headers, "hc-9")
    await api.client.post(
        "/api/v1/activity/goals",
        json={"metric": "steps", "period": "daily", "target": 8000},
        headers=headers,
    )

    async with api.db() as session:
        await restore_steps(session, None)

    _, me = await log_in(api)
    assert (me["settings"]["hr_to_account"], me["settings"]["activity_to_account"]) == (False, False)
    assert (await rows(api, HeartRateSummary), await rows(api, ActivityDailySummary)) == (0, 0)
    assert (await rows(api, ImportedWorkout), await rows(api, ActivityGoal)) == (1, 1)  # not under a switch
    async with api.db() as session:
        consents = await session.scalars(
            select(UserConsent).where(UserConsent.kind.in_(["heart_rate", "activity"]))
        )
        assert all(consent.withdrawn_at for consent in consents)


async def test_an_account_verified_since_the_backup_can_log_in(api: Api, settings: Settings) -> None:
    """Unverified, it was only an email in the backup: its profile, settings and consents come too."""
    before = (await sign_up(api, "asha@example.com"))["user"]
    async with api.db() as session:
        await session.execute(update(Profile).values(date_of_birth=date(1990, 5, 17)))
        await session.commit()
    async with live_as_of_now(settings) as live:
        live_consents = {tuple(row) for row in await live.execute(select(UserConsent.__table__))}
        async with api.db() as session:  # the copy
            for owned in (Profile, UserSettings, UserConsent):
                await session.execute(delete(owned))
            await session.execute(update(User).values(email_verified_at=None, password_hash=None))
            await session.commit()
        async with api.db() as session:
            await restore_steps(session, live)

    response = await login(api.client, "asha@example.com")

    assert response.status_code == 200, response.text
    profile = response.json()["user"]["profile"]
    assert profile["full_name"] == before["profile"]["full_name"]
    assert profile["date_of_birth"] == "1990-05-17"
    async with api.db() as session:
        assert {tuple(row) for row in await session.execute(select(UserConsent.__table__))} == live_consents
    assert len(live_consents) == 2  # terms and privacy notice


async def test_connections_changed_since_the_backup_follow_live(api: Api, settings: Settings) -> None:
    """Removing a connection deletes that platform's activity again, also when it was connected again since;
    a plain "Disconnect" and a shorter list of allowed types hold."""
    removed, again, plain, narrowed = [
        await activity_ready(api, f"{name}@example.com") for name in ("removed", "again", "plain", "narrowed")
    ]
    steps = day_total("2026-12-03", "steps", 8000, "count")
    for headers in (removed, again, plain, narrowed):
        await sync_activity(api.client, headers, [steps])

    async def connections() -> dict[str, tuple[uuid.UUID, str, list[str]]]:
        query = select(User.email, ConnectedHealthSource).join(
            ConnectedHealthSource, ConnectedHealthSource.user_id == User.id
        )
        async with api.db() as session:
            return {
                email.split("@")[0]: (row.id, row.status, row.granted_types)
                for email, row in await session.execute(query)
            }

    backup = await connections()

    async def disconnect(headers: dict[str, str], name: str, remove: str) -> None:
        url = f"/api/v1/health-connections/{backup[name][0]}?delete_data={remove}"
        assert (await api.client.delete(url, headers=headers)).status_code == 204

    await disconnect(removed, "removed", "true")
    await disconnect(again, "again", "true")
    await connect_health(api.client, again)
    await disconnect(plain, "plain", "false")
    await connect_health(api.client, narrowed, ["steps_read"])
    on_live = await connections()
    async with live_as_of_now(settings) as live, api.db() as session:
        # The copy: every connection and its day as in the backup.
        await session.execute(delete(ConnectedHealthSource))
        await session.execute(delete(ActivityDailySummary))
        for email, user in (await copy_accounts(api)).items():
            connection_id, status, granted = backup[email.split("@")[0]]
            session.add(
                ConnectedHealthSource(
                    id=connection_id,
                    user_id=user.id,
                    platform="health_connect",
                    status=status,
                    granted_types=granted,
                )
            )
            session.add(
                ActivityDailySummary(
                    user_id=user.id,
                    day=date(2026, 12, 3),
                    metric="steps",
                    value=8000,
                    source_platform="health_connect",
                )
            )
        await session.commit()
        await restore_steps(session, live)

    assert await connections() == on_live
    assert on_live.keys() == {"again", "plain", "narrowed"}
    async with api.db() as session:
        query = select(User.email).join(ActivityDailySummary, ActivityDailySummary.user_id == User.id)
        assert set(await session.scalars(query)) == {"plain@example.com", "narrowed@example.com"}


async def test_an_account_live_does_not_have_loses_what_its_switches_saved(
    api: Api, settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    """Gone from live without a line in its deletion list: nothing says what the person chose since, so it
    goes like without a live database."""
    await with_health_data(api, "ravi@example.com")
    ravi = (await copy_accounts(api))["ravi@example.com"].id
    async with live_as_of_now(settings) as live:
        await with_health_data(api, "asha@example.com")  # only in the copy
        async with api.db() as session:
            await restore_steps(session, live)

    asha = (await copy_accounts(api))["asha@example.com"].id
    async with api.db() as session:
        consents = {
            (row.user_id, row.kind): row.withdrawn_at is not None
            for row in await session.scalars(select(UserConsent))
        }
        saved = [
            list(await session.scalars(select(table.user_id)))
            for table in (HeartRateSummary, ActivityDailySummary, ConnectedHealthSource)
        ]
    assert consents == {
        (user_id, kind): user_id == asha and kind in ("heart_rate", "activity")
        for user_id in (asha, ravi)
        for kind in ("terms", "privacy_notice", "heart_rate", "activity")
    }
    assert saved == [[ravi], [ravi], [ravi]]
    _, me = await log_in(api)
    assert (me["settings"]["hr_to_account"], me["settings"]["activity_to_account"]) == (False, False)
    assert "1 accounts are missing on the live database" in capsys.readouterr().out


async def test_every_consent_follows_live(api: Api, settings: Settings) -> None:
    """A newer privacy notice accepted since the backup stays accepted."""
    headers = await signed_in(api)
    newer = {"kind": "privacy_notice", "version": "2026-12-99"}
    assert (await api.client.post("/api/v1/me/consents", json=newer, headers=headers)).status_code == 201
    async with live_as_of_now(settings) as live, api.db() as session:
        live_consents = {tuple(row) for row in await live.execute(select(UserConsent.__table__))}
        await session.execute(delete(UserConsent).where(UserConsent.version == newer["version"]))
        await session.commit()
        await restore_steps(session, live)

    async with api.db() as session:
        assert {tuple(row) for row in await session.execute(select(UserConsent.__table__))} == live_consents
    assert len(live_consents) == 3


async def test_a_closed_account_stays_closed_and_frees_its_email(api: Api, settings: Settings) -> None:
    """Live still says `active` for one (only its list has the deletion), and another account took the
    address of a purged one."""
    for email in ("closed@example.com", "purged@example.com", "ravi@example.com"):
        await sign_up(api, email)
    accounts = await copy_accounts(api)
    closed, purged, ravi = (accounts[f"{name}@example.com"].id for name in ("closed", "purged", "ravi"))
    async with api.db() as session:
        session.add_all([DeletionLog(user_id=closed), DeletionLog(user_id=purged)])
        await session.execute(delete(User).where(User.id == purged))
        await session.execute(update(User).where(User.id == ravi).values(email="purged@example.com"))
        await session.commit()
    async with live_as_of_now(settings) as live, api.db() as session:
        await session.execute(update(User).where(User.id == ravi).values(email="ravi@example.com"))
        session.add(User(id=purged, email="purged@example.com"))
        await session.execute(delete(DeletionLog))
        await session.commit()
        await restore_steps(session, live)

    async with api.db() as session:
        status = dict((await session.execute(select(User.id, User.status))).all())
    assert status == {closed: "deleted", purged: "deleted", ravi: "active"}
    assert (await emails(api))[ravi] == "purged@example.com"


# --- the whole script ---


async def run_script(api: Api, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """`main()` on the test database and Redis, with the in-memory storage."""

    @asynccontextmanager
    async def storage(_: Settings) -> AsyncIterator[Any]:
        yield api.storage

    monkeypatch.setattr(after_restore, "get_settings", lambda: settings)
    monkeypatch.setattr(after_restore, "s3_storage", storage)
    await after_restore.main()


async def test_a_workout_edited_after_the_backup_is_saved_when_the_phone_sends_it_again(
    catalog_api: Api, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Redis isn't restored: it still knows the edit as saved and would answer 200 without writing."""
    api = catalog_api
    headers = await signed_in(api)
    body = workout_body()
    await put_workout(api.client, headers, body)
    edited = body | {"name": "Edited after the backup"}
    await put_workout(api.client, headers, edited)
    async with api.db() as session:
        await session.execute(update(UserWorkout).values(name=body["name"]))  # the copy has the older one
        await session.commit()
    monkeypatch.setenv("NO_LIVE_DATABASE", "1")

    await run_script(api, settings, monkeypatch)
    headers, _ = await log_in(api)
    sent_again = await put_workout(api.client, headers, edited)

    assert sent_again.status_code == 200
    stored = (await api.client.get(f"/api/v1/workouts/{body['client_uuid']}", headers=headers)).json()
    assert stored["name"] == "Edited after the backup"


@pytest.mark.parametrize("with_live", [True, False])
async def test_nobody_keeps_the_catalogue_from_before_the_restore(
    catalog_api: Api, settings: Settings, with_live: bool
) -> None:
    """The copy's version would count through the live one's numbers again: the same ETag, other content."""
    api = catalog_api

    async def set_catalogue(version: int, label: str) -> None:
        async with api.db() as session:
            await session.execute(
                update(Configuration)
                .where(Configuration.key == ConfigKey.CATALOG_VERSION)
                .values(value=version)
            )
            await session.execute(update(MuscleGroup).values(icon_label=label))
            await session.commit()

    await set_catalogue(41, "Lost edit")
    before = await api.client.get("/api/v1/catalog")  # now in the server's cache and on a phone
    async with live_as_of_now(settings) as live:
        await set_catalogue(40, "From the backup")
        async with api.db() as session:
            await restore_steps(session, live if with_live else None)
            await session.execute(update(MuscleGroup).values(icon_label="New edit"))
            await bump_catalog_version(session)
            await session.commit()

    after = await api.client.get("/api/v1/catalog", headers={"If-None-Match": before.headers["ETag"]})

    assert after.status_code == 200
    assert {group["icon_label"] for group in after.json()["muscle_groups"]} == {"New edit"}


async def test_a_failed_purge_makes_the_run_fail(
    api: Api, settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The runbook starts the services only after a run that succeeded."""
    user = (await sign_up(api, "asha@example.com"))["user"]
    async with api.db() as session:
        session.add(DeletionLog(user_id=uuid.UUID(user["id"])))
        await session.commit()
    monkeypatch.setenv("NO_LIVE_DATABASE", "1")
    with monkeypatch.context() as broken:
        broken.setattr(api.storage, "delete_prefix", AsyncMock(side_effect=ConnectionError))
        with pytest.raises(SystemExit) as stopped:
            await run_script(api, settings, monkeypatch)
    failed = capsys.readouterr()

    await run_script(api, settings, monkeypatch)
    succeeded = capsys.readouterr()

    assert stopped.value.code == 1
    assert "0 purged, 1 failed: run again" in failed.out
    assert succeeded.out.endswith("after_restore: 1 purged, 0 failed\n")


async def test_the_live_and_the_restored_database_must_differ(
    api: Api, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    await sign_up(api, "asha@example.com")
    monkeypatch.setenv("LIVE_DATABASE_URL", settings.database_url.replace("localhost", "127.0.0.1"))

    with pytest.raises(SystemExit, match="same database"):
        await run_script(api, settings, monkeypatch)

    assert await rows(api, RefreshToken) == 1


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({}, "NO_LIVE_DATABASE=1"),
        ({"NO_LIVE_DATABASE": "1", "LIVE_DATABASE_HOST": "old"}, "NO_LIVE_DATABASE=1"),
        ({"NEW_RESTORE": "1", "LIVE_DATABASE_HOST": "old"}, "only for a restore without"),
    ],
)
def test_an_unclear_start_is_refused(
    env: dict[str, str], message: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("LIVE_DATABASE_URL", "LIVE_DATABASE_HOST", "NO_LIVE_DATABASE", "NEW_RESTORE"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    with pytest.raises(SystemExit, match=message):
        live_url("postgresql+asyncpg://app@restored/db")


async def test_the_script_deletes_the_same_tables_as_each_switch() -> None:
    deleted: dict[str, set[Any]] = {switch: set() for switch in SWITCHES}
    for switch, (_, _, delete_copies) in SWITCHES.items():
        session = AsyncMock()
        await delete_copies(session, uuid.uuid4())
        deleted[switch] = {call.args[0].table for call in session.execute.await_args_list}

    assert deleted == {
        switch: {model.__table__ for model in models} for switch, models in SAVED_BY_SWITCH.items()
    }
