"""After a restore (scripts/after_restore.py, docs/runbooks/restore.md): an account deleted on the live
database after the backup was taken is closed again and purged before anyone can use it, everyone is signed
out, every account takes its email, verification, password hash, status and sign-in links from the live
database, and staff accounts their role."""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select

from app.core.config import Settings
from app.core.security import hash_password
from app.db.session import create_engine
from app.models.auth import AuthIdentity, RefreshToken, User, UserRole
from app.models.privacy import DeletionLog
from app.services.retention import retry_purges
from scripts.after_restore import (
    LiveAccount,
    close_again,
    live_accounts,
    lock_down,
    match_live_accounts,
    match_live_roles,
    read_live,
)
from tests.conftest import Api
from tests.helpers import bearer, login, sign_up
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
