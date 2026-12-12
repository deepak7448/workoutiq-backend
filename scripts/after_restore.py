"""After a database restore, before the API takes traffic (docs/runbooks/restore.md). In the restored copy:

1. every account deleted on the live database is closed again (DPDP: an erased person stays erased), then
   purged here and now;
2. everyone is signed out (all refresh tokens go, committed on its own so it holds whatever fails later): a
   session from the backup's time must not come back;
3. every account takes its email, verification time, password hash and status from the live database, loses
   the Google/Apple sign-in links the live one no longer has, and every staff account takes its role (user
   decision 2026-12-12): a password changed, an account suspended, a link removed or a staff role removed
   after the backup stays so. Without a live database the staff accounts are printed, to check by hand
   against the audit log.

    LIVE_DATABASE_URL=<live> DATABASE_URL=<restored copy> uv run python -m scripts.after_restore

Both URLs in the app's form (postgresql+asyncpg://…). On AWS give LIVE_DATABASE_HOST instead (the live
instance's endpoint; same login and database name), so no password goes into the task's overrides. Both are
optional: after a point-in-time restore to the moment of failure the copy is already current. The purge uses
the normal settings (REDIS_URL, S3_*), so it also removes the files of those accounts that came back with a
storage restore. Safe to run again. It prints counts and staff user ids only (the incident record).
"""

import asyncio
import os
import uuid
from collections.abc import AsyncIterable, AsyncIterator, Sequence
from datetime import datetime, timedelta

from redis.asyncio import Redis
from sqlalchemy import (
    DateTime,
    Text,
    Uuid,
    all_,
    case,
    cast,
    column,
    delete,
    func,
    literal,
    make_url,
    or_,
    select,
    update,
    values,
)
from sqlalchemy.dialects.postgresql import ARRAY, insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession, async_sessionmaker

from app.clients.storage import s3_storage
from app.core.config import get_settings
from app.db.session import create_engine
from app.models.auth import AuthIdentity, RefreshToken, User, UserRole
from app.models.privacy import DeletionLog
from app.services.retention import retry_purges

Deletion = tuple[uuid.UUID, datetime]  # user id, when the account was closed
# user id, email, email verified at, password hash, status, its sign-in links' ids
LiveAccount = tuple[uuid.UUID, str, datetime | None, str | None, str, list[uuid.UUID]]
LIVE_BATCH = 1000  # live accounts per UPDATE … FROM (VALUES …)


async def read_live(live: AsyncConnection) -> tuple[list[Deletion], dict[uuid.UUID, str]]:
    """The live database's deletion list and its staff roles (both short)."""
    deletions = await live.execute(select(DeletionLog.user_id, DeletionLog.requested_at))
    roles = await live.execute(select(UserRole.user_id, UserRole.role))
    return [(user_id, at) for user_id, at in deletions], {user_id: role for user_id, role in roles}


async def live_accounts(live: AsyncConnection) -> AsyncIterator[Sequence[LiveAccount]]:
    """Every live account's id, email, verification time, password hash, status and sign-in link ids, a batch
    at a time (streamed: it is every account)."""
    links = (
        select(func.coalesce(func.array_agg(AuthIdentity.id), literal([], ARRAY(Uuid))))
        .where(AuthIdentity.user_id == User.id)
        .scalar_subquery()
    )
    accounts = select(User.id, User.email, User.email_verified_at, User.password_hash, User.status, links)
    result = await live.stream(accounts)
    async for batch in result.partitions(LIVE_BATCH):
        yield [tuple(row) for row in batch]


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
        .values(status="deleted", deleted_at=func.coalesce(User.deleted_at, func.now()))
    )
    await session.execute(delete(RefreshToken).where(RefreshToken.user_id.in_(listed)))
    await session.commit()
    unpurged = select(func.count()).select_from(DeletionLog).where(DeletionLog.purged_at.is_(None))
    return await session.scalar(unpurged) or 0


async def sign_everyone_out(session: AsyncSession) -> int:
    """Every phone and admin session of the restored copy ends, committed at once: whatever fails after, no
    session from the backup's time is left. Returns how many."""
    ended = len(list(await session.scalars(delete(RefreshToken).returning(RefreshToken.id))))
    await session.commit()
    return ended


async def match_live_accounts(
    session: AsyncSession, live: AsyncIterable[Sequence[LiveAccount]]
) -> tuple[int, int]:
    """Each account of the copy takes its live email, verification time, password hash and status, and loses
    the sign-in links the live database no longer has (not committed here). Accounts and links only on the
    live database (made after the backup) aren't added. Returns how many accounts changed and how many links
    went."""
    changed = unlinked = 0
    new_emails: list[tuple[uuid.UUID, str]] = []
    async for batch in live:
        rows = values(
            column("id", Uuid),
            column("email", Text),  # text, not citext: a change of case counts as a change
            column("email_verified_at", DateTime(timezone=True)),
            column("password_hash", Text),
            column("status", Text),
            column("link_ids", ARRAY(Uuid)),
            name="live",
        ).data(list(batch))
        email_differs = User.email.is_distinct_from(rows.c.email)
        # A NULL in VALUES is untyped: a batch where every one is NULL would compare text with a timestamp.
        verified_at = cast(rows.c.email_verified_at, DateTime(timezone=True))
        differs = or_(
            email_differs,
            User.email_verified_at.is_distinct_from(verified_at),
            User.password_hash.is_distinct_from(rows.c.password_hash),
            User.status.is_distinct_from(rows.c.status),
        )
        # A changed email waits under a placeholder until every changed one is cleared: two accounts that
        # swapped emails would otherwise hit uq_users_email (checked row by row).
        placeholder = literal("restore-") + cast(User.id, Text)
        statement = (
            update(User)
            .where(User.id == rows.c.id, differs)
            .values(
                email=case((email_differs, placeholder), else_=User.email),
                email_verified_at=verified_at,
                password_hash=rows.c.password_hash,
                status=rows.c.status,
            )
            .returning(User.id, User.email, rows.c.email)
            .execution_options(synchronize_session=False)
        )
        for user_id, email, live_email in await session.execute(statement):
            changed += 1
            if email != live_email:
                new_emails.append((user_id, live_email))
        unlink = (
            delete(AuthIdentity)
            .where(AuthIdentity.user_id == rows.c.id, AuthIdentity.id != all_(rows.c.link_ids))
            .returning(AuthIdentity.id)
        )
        unlinked += len((await session.scalars(unlink)).all())
    for start in range(0, len(new_emails), LIVE_BATCH):
        emails = values(column("id", Uuid), column("email", Text), name="live_email").data(
            new_emails[start : start + LIVE_BATCH]
        )
        await session.execute(
            update(User)
            .where(User.id == emails.c.id)
            .values(email=emails.c.email)
            .execution_options(synchronize_session=False)
        )
    return changed, unlinked


async def match_live_roles(session: AsyncSession, live: dict[uuid.UUID, str]) -> tuple[list[str], int]:
    """Each staff account of the copy takes its live role (not committed here); one that isn't staff on the
    live database (or is gone from it) loses its role. Returns the changes, and how many live staff accounts
    aren't staff in the copy (made staff after the backup: grant them again in the admin if still wanted)."""
    changes = []
    restored = {
        user_id: role for user_id, role in await session.execute(select(UserRole.user_id, UserRole.role))
    }
    for user_id, role in restored.items():
        live_role = live.get(user_id)
        if live_role == role:
            continue
        if live_role is None:
            await session.execute(delete(UserRole).where(UserRole.user_id == user_id))
        else:
            await session.execute(update(UserRole).where(UserRole.user_id == user_id).values(role=live_role))
        changes.append(f"{user_id} role {role} -> {live_role or 'none'}")
    return changes, len(live.keys() - restored.keys())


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


def live_url(database_url: str) -> str | None:
    if host := os.environ.get("LIVE_DATABASE_HOST"):
        return make_url(database_url).set(host=host).render_as_string(hide_password=False)
    return os.environ.get("LIVE_DATABASE_URL")


async def restore_steps(session: AsyncSession, live: AsyncConnection | None) -> None:
    """Steps 1 (closing again; the purge follows in `main`), 2 and 3."""
    saved, live_roles = await read_live(live) if live else ([], {})
    print(f"after_restore: {len(saved)} deletions listed on the live database")
    print(f"after_restore: {await close_again(session, saved)} accounts closed again, to purge")
    await lock_down(session, live_accounts(live) if live else None, live_roles)


async def main() -> None:
    settings = get_settings()
    url = live_url(settings.database_url)
    copy_engine = create_engine(settings.database_url)
    live_engine = create_engine(url) if url else None
    redis = Redis.from_url(settings.redis_url)
    total = failed = 0
    async with (
        s3_storage(settings) as storage,
        async_sessionmaker(copy_engine, expire_on_commit=False)() as session,
    ):
        if live_engine is None:
            await restore_steps(session, None)
        else:
            async with live_engine.connect() as live:
                await restore_steps(session, live)
            await live_engine.dispose()
        # Batches of 100, every listed account at once (no 1-hour wait), until a batch purges nothing.
        while True:
            purged, failed = await retry_purges(session, storage, redis, retry_after=timedelta(0))
            total += purged
            if purged == 0:
                break
    await redis.aclose()
    await copy_engine.dispose()
    print(f"after_restore: {total} purged, {failed} failed (run again; the nightly purge retries them too)")


if __name__ == "__main__":
    asyncio.run(main())
