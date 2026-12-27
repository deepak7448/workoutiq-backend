"""After a database restore, before the API takes traffic (docs/runbooks/restore.md). In the restored copy:

1. every account deleted on the live database is closed again (DPDP: an erased person stays erased), then
   purged here and now;
2. everyone is signed out (all refresh tokens go, committed on its own so it holds whatever fails later): a
   session from the backup's time must not come back. `users.restored_at` gets the time of this run: each
   phone sees it after its next log-in and sends its data again (user decision 2026-12-16);
3. every account takes its email, verification time, password hash and status from the live database, loses
   the Google/Apple sign-in links the live one no longer has, and every staff account takes its role (user
   decision 2026-12-12): a password changed, an account suspended, a link removed or a staff role removed
   after the backup stays so. Without a live database the staff accounts are printed, to check by hand
   against the audit log;
4. the two "Save … to your account" switches (heart rate, activity), the health connections and all consents
   follow the live database too, and what a switch or "Disconnect and remove" had deleted since the backup is
   deleted again. Without a live database every switch goes off and the saved heart rate and activity go: the
   copy can't know who turned one off since, and keeping what someone refused is worse than asking again;
5. the answers Redis remembers for repeated requests are forgotten: they are about the state from before the
   restore, and a phone sending an edit again would be told "already saved".

The catalogue also gets a version never used before, so no cache or phone keeps content the restore lost.

    LIVE_DATABASE_URL=<live> DATABASE_URL=<restored copy> uv run python -m scripts.after_restore

Both URLs in the app's form (postgresql+asyncpg://…). On AWS give LIVE_DATABASE_HOST instead (the live
instance's endpoint; same login and database name), so no password goes into the task's overrides. Only when
no live database can be read: NO_LIVE_DATABASE=1. The copy must be at the code's migration (`alembic upgrade
head` first). The purge uses the normal settings (REDIS_URL, S3_*), so it also removes the files of those
accounts that came back with a storage restore. Safe to run again until people sign in to the copy; after that
it refuses, because it would undo what they did since (NEW_RESTORE=1, only without a live database: this copy
is from a newer restore). It prints counts and staff user ids only (the incident record).
"""

import asyncio
import os
import sys
import time
import uuid
from collections.abc import AsyncIterable, Sequence
from datetime import timedelta

from redis.asyncio import Redis
from sqlalchemy import Text, cast, delete, func, literal, make_url, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession, async_sessionmaker

from app.clients.storage import s3_storage
from app.core.config import REDIS_OPTIONS, get_settings
from app.core.redis_keys import delete_matching
from app.db.session import JOB_STATEMENT_TIMEOUT_S, create_engine
from app.models.auth import RefreshToken, User, UserRole
from app.models.configuration import ConfigKey, Configuration
from app.models.privacy import DeletionLog
from app.services.retention import retry_purges
from scripts.restore_from_live import (
    Deletion,
    LiveAccount,
    add_missing_profiles,
    live_accounts,
    match_live_accounts,
    match_live_privacy,
    match_live_roles,
    read_live,
    turn_switches_off,
)


def live_url(database_url: str) -> str | None:
    """None only when the operator says there is no live database: forgetting its address would delete
    everyone's saved heart rate and activity."""
    url = os.environ.get("LIVE_DATABASE_URL")
    if host := os.environ.get("LIVE_DATABASE_HOST"):
        url = make_url(database_url).set(host=host).render_as_string(hide_password=False)
    no_live = os.environ.get("NO_LIVE_DATABASE") == "1"
    if bool(url) == no_live:
        sys.exit(
            "after_restore: give LIVE_DATABASE_HOST or LIVE_DATABASE_URL, or NO_LIVE_DATABASE=1 when no live "
            "database can be read (that turns off everyone's heart-rate and activity switches and deletes "
            "what they saved)"
        )
    if url and os.environ.get("NEW_RESTORE") == "1":
        sys.exit("after_restore: NEW_RESTORE=1 is only for a restore without a live database")
    return url


async def refuse_same_database(session: AsyncSession, live: AsyncConnection) -> None:
    """Compares the servers themselves: two addresses can lead to one database."""
    identity = text(
        "SELECT pg_postmaster_start_time(), oid FROM pg_database WHERE datname = current_database()"
    )
    if (await session.execute(identity)).one() == (await live.execute(identity)).one():
        sys.exit("after_restore: the live database and the restored copy are the same database")


async def refuse_after_sign_ins(session: AsyncSession, live: AsyncConnection | None) -> None:
    """Stops when this copy was already handled and people have signed in since. A copy that still has its
    backup's sessions looks the same, but its `restored_at` is no newer than the live one; without a live
    database only the operator knows."""
    newest = select(func.max(User.restored_at))
    handled_at = await session.scalar(newest)
    if handled_at is None or (live is None and os.environ.get("NEW_RESTORE") == "1"):
        return
    live_handled_at = await live.scalar(newest) if live else None
    if live_handled_at and handled_at <= live_handled_at:
        return
    if await session.scalar(select(RefreshToken.id).limit(1)):
        hint = "" if live else " If this copy is from a newer restore, set NEW_RESTORE=1."
        sys.exit(
            f"after_restore: already run on {handled_at:%Y-%m-%d %H:%M} UTC and people have signed in since. "
            f"Running it again would undo their changes.{hint}"
        )


async def close_again(session: AsyncSession, saved: list[Deletion]) -> int:
    """One transaction: the live list joins this copy's, every listed account still here is closed and
    queued for its purge again. Returns how many wait for a purge."""
    if saved:
        rows = [{"user_id": user_id, "requested_at": requested_at} for user_id, requested_at in saved]
        await session.execute(
            insert(DeletionLog).values(rows).on_conflict_do_nothing(index_elements=["user_id"])
        )
    listed = select(DeletionLog.user_id)
    await session.execute(
        update(DeletionLog).where(DeletionLog.user_id.in_(select(User.id))).values(purged_at=None)
    )
    await session.execute(
        update(User)
        .where(User.id.in_(listed))
        .values(
            status="deleted",
            deleted_at=func.coalesce(User.deleted_at, func.now()),
            # Free before the purge: another account may have this address on the live database by now.
            email=literal("deleted-") + cast(User.id, Text),
        )
    )
    await session.execute(delete(RefreshToken).where(RefreshToken.user_id.in_(listed)))
    await session.commit()
    unpurged = select(func.count()).select_from(DeletionLog).where(DeletionLog.purged_at.is_(None))
    return await session.scalar(unpurged) or 0


async def sign_everyone_out(session: AsyncSession) -> int:
    """Every phone and admin session of the restored copy ends and every account is marked restored, committed
    at once: whatever fails after, no session from the backup's time is left. Returns how many sessions."""
    ended = len(list(await session.scalars(delete(RefreshToken).returning(RefreshToken.id))))
    await session.execute(update(User).values(restored_at=func.now()))
    await session.commit()
    return ended


async def print_staff(session: AsyncSession) -> None:
    """Without a live database: the copy's staff accounts, to check by hand against the audit log."""
    print("after_restore: no live database: check these staff accounts against the audit log by hand")
    staff = select(UserRole.user_id, UserRole.role, User.status).join(User, User.id == UserRole.user_id)
    for user_id, role, status in await session.execute(staff):
        print(f"after_restore:   {user_id} {role} {status}")


async def lock_down(
    session: AsyncSession,
    accounts: AsyncIterable[Sequence[LiveAccount]] | None,
    live_roles: dict[uuid.UUID, str],
) -> None:
    """Step 2, committed first on its own; then step 3 in one transaction."""
    print(f"after_restore: {await sign_everyone_out(session)} sessions ended (everyone signs in again)")
    if accounts is None:
        await print_staff(session)
        return
    changed, unlinked = await match_live_accounts(session, accounts)
    print(f"after_restore: {changed} accounts took their live email, verification, password or status")
    print(f"after_restore: {unlinked} Google/Apple sign-in links removed (gone from the live database)")
    changes, not_staff_here = await match_live_roles(session, live_roles)
    print(f"after_restore: {len(changes)} staff role changes from the live database")
    for change in changes:
        print(f"after_restore:   {change}")
    print(
        f"after_restore: {not_staff_here} live staff accounts aren't staff in the copy "
        "(grant again if still wanted)"
    )
    await session.commit()


async def renew_catalog_version(session: AsyncSession) -> None:
    """The copy's version is lower and would count through the live one's numbers again, so caches and phones
    would take lost content for the new one (ETags follow the version). The time in seconds is above any count
    of edits and any earlier restore, with or without a live database. Not committed here."""
    await session.execute(
        update(Configuration)
        .where(Configuration.key == ConfigKey.CATALOG_VERSION)
        .values(value=int(time.time()))
    )


async def restore_steps(session: AsyncSession, live: AsyncConnection | None) -> None:
    """Steps 1 (closing again; the purge follows in `main`) to 4, and the new catalogue version."""
    await refuse_after_sign_ins(session, live)
    saved, live_roles = await read_live(live) if live else ([], {})
    print(f"after_restore: {len(saved)} deletions listed on the live database")
    print(f"after_restore: {await close_again(session, saved)} accounts closed again, to purge")
    await lock_down(session, live_accounts(live) if live else None, live_roles)
    if live:
        added = await add_missing_profiles(session, live)
        switches, disconnected, missing = await match_live_privacy(session, live)
        print(f"after_restore: {added} accounts verified since the backup got their profile and settings")
        print(f"after_restore: {switches} heart-rate / activity switches took their live value")
        print(f"after_restore: {disconnected} health connections removed (gone from the live database)")
        print(
            f"after_restore: {missing} accounts are missing on the live database and its deletion list: "
            "their heart-rate and activity switches are off"
        )
    else:
        switches = await turn_switches_off(session)
        print(f"after_restore: no live database: {switches} heart-rate / activity switches turned off")
    await renew_catalog_version(session)
    await session.commit()


async def forget_answers(redis: Redis) -> None:
    """Step 5: the replay hashes of ARCHITECTURE §8."""
    for pattern in ("idem:*", "ik:*"):
        await delete_matching(redis, pattern)


async def main() -> None:
    settings = get_settings()
    url = live_url(settings.database_url)
    copy_engine = create_engine(settings, statement_timeout_s=JOB_STATEMENT_TIMEOUT_S)
    live_engine = create_engine(settings, url, statement_timeout_s=JOB_STATEMENT_TIMEOUT_S) if url else None
    redis = Redis.from_url(settings.redis_url, **REDIS_OPTIONS)
    total = failed = 0
    async with (
        s3_storage(settings) as storage,
        async_sessionmaker(copy_engine, expire_on_commit=False)() as session,
    ):
        if live_engine is None:
            await restore_steps(session, None)
        else:
            async with live_engine.connect() as live:
                await refuse_same_database(session, live)
                await restore_steps(session, live)
            await live_engine.dispose()
        await forget_answers(redis)
        # Batches of 100, every listed account at once (no 1-hour wait), until a batch purges nothing.
        while True:
            purged, failed = await retry_purges(session, storage, redis, retry_after=timedelta(0))
            total += purged
            if purged == 0:
                break
    await redis.aclose()
    await copy_engine.dispose()
    if failed:
        print(f"after_restore: {total} purged, {failed} failed: run again before starting the services")
        sys.exit(1)
    print(f"after_restore: {total} purged, 0 failed")


if __name__ == "__main__":
    asyncio.run(main())
