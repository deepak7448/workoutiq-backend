"""What scripts/after_restore.py takes from the live database, so that what people and staff did after the
backup stays done. Nothing here commits. Everyone's rows go in batches: it is every account."""

import uuid
from collections.abc import AsyncIterable, AsyncIterator, Collection, Sequence
from datetime import datetime
from itertools import batched
from typing import Any

from sqlalchemy import (
    ColumnElement,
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
    or_,
    select,
    true,
    tuple_,
    update,
    values,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.models.activity import ActivityDailySummary, ActivitySession, ConnectedHealthSource
from app.models.auth import AuthIdentity, Profile, User, UserConsent, UserRole, UserSettings
from app.models.imports import HeartRateSummary
from app.models.privacy import DeletionLog
from app.repositories.users import add_profile
from app.services.users import SWITCHES

Deletion = tuple[uuid.UUID, datetime]  # user id, when the account was closed
# user id, email, email verified at, password hash, status, its sign-in links' ids
LiveAccount = tuple[uuid.UUID, str, datetime | None, str | None, str, list[uuid.UUID]]
LIVE_BATCH = 1000  # accounts per statement
# What each privacy switch saves and, going off, deletes (app/services/users.py `SWITCHES` does it for one
# person; a test compares the tables).
SAVED_BY_SWITCH: dict[str, tuple[Any, ...]] = {
    "hr_to_account": (HeartRateSummary,),
    "activity_to_account": (ActivityDailySummary, ActivitySession, ConnectedHealthSource),
}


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


async def match_live_accounts(
    session: AsyncSession, live: AsyncIterable[Sequence[LiveAccount]]
) -> tuple[int, int]:
    """Each account of the copy takes its live email, verification time, password hash and status, and loses
    the sign-in links the live database no longer has (not committed here). Accounts and links only on the
    live database (made after the backup) aren't added, and a closed account stays closed. Returns how many
    accounts changed and how many links went."""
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
            .where(User.id == rows.c.id, differs, User.id.not_in(select(DeletionLog.user_id)))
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


async def add_missing_profiles(session: AsyncSession, live: AsyncConnection) -> int:
    """An account unverified in the backup is only an email there; now that it is verified as on live, it gets
    the profile and settings verifying writes, or its log-in fails. Not committed here. Returns how many."""
    query = (
        select(User.id)
        .outerjoin(Profile, Profile.user_id == User.id)
        .where(User.email_verified_at.is_not(None), Profile.user_id.is_(None))
    )
    missing = (await session.scalars(query)).all()
    for user_id in missing:
        person = select(Profile.full_name, Profile.date_of_birth).where(Profile.user_id == user_id)
        full_name, date_of_birth = (await live.execute(person)).one()
        await add_profile(session, user_id, full_name, date_of_birth)
    await session.flush()
    return len(missing)


async def match_live_privacy(session: AsyncSession, live: AsyncConnection) -> tuple[int, int, int]:
    """Every account takes its live privacy switches, consents and health connections, and what it had deleted
    with them since the backup is deleted again. Returns how many switches changed, connections went, and
    accounts live doesn't have (nothing says what they chose since: their switches go off)."""
    switches = disconnected = missing = 0
    closed = select(DeletionLog.user_id)  # purged right after this
    everyone = (await session.scalars(select(User.id).where(User.id.not_in(closed)))).all()
    for batch in batched(everyone, LIVE_BATCH):
        user_ids = (await live.scalars(select(User.id).where(User.id.in_(batch)))).all()
        if gone := set(batch) - set(user_ids):
            missing += len(gone)
            await turn_switches_off(session, gone)
        switches += await match_switches(session, live, user_ids)
        disconnected += await delete_removed_connections(session, live, user_ids)
        for table in (ConnectedHealthSource, UserConsent):
            await take_live_rows(session, live, table, user_ids)
    return switches, disconnected, missing


async def turn_switches_off(session: AsyncSession, user_ids: Collection[uuid.UUID] | None = None) -> int:
    """For accounts (None: everyone) with nothing on a live database to follow: both privacy switches off,
    their consents withdrawn and what they saved deleted. Returns how many switches went off."""

    def theirs(table: Any) -> ColumnElement[bool]:
        return true() if user_ids is None else table.user_id.in_(user_ids)

    turned_off = 0
    for switch, saved in SAVED_BY_SWITCH.items():
        off = (
            update(UserSettings)
            .where(getattr(UserSettings, switch), theirs(UserSettings))
            .values({switch: False, f"{switch}_changed_at": func.now()})
            .returning(UserSettings.user_id)
        )
        turned_off += len((await session.scalars(off)).all())
        for table in saved:
            await session.execute(delete(table).where(theirs(table)))
        kind = SWITCHES[switch][0]
        await session.execute(
            update(UserConsent)
            .where(UserConsent.kind == kind, UserConsent.withdrawn_at.is_(None), theirs(UserConsent))
            .values(withdrawn_at=func.now())
        )
    return turned_off


async def match_switches(session: AsyncSession, live: AsyncConnection, user_ids: Sequence[uuid.UUID]) -> int:
    changed_total = 0
    for switch, saved in SAVED_BY_SWITCH.items():
        changed_at = f"{switch}_changed_at"
        states = select(
            UserSettings.user_id, getattr(UserSettings, switch), getattr(UserSettings, changed_at)
        ).where(UserSettings.user_id.in_(user_ids))
        here = {user_id: state for user_id, *state in await session.execute(states)}
        there = {user_id: state for user_id, *state in await live.execute(states)}
        changed = [user_id for user_id in here.keys() & there.keys() if here[user_id] != there[user_id]]
        if not changed:
            continue
        await session.execute(
            update(UserSettings),
            [
                {"user_id": user_id, switch: there[user_id][0], changed_at: there[user_id][1]}
                for user_id in changed
            ],
        )
        # A switch changed since the backup was off at some time since, also when it is on again.
        for table in saved:
            await session.execute(delete(table).where(table.user_id.in_(changed)))
        changed_total += len(changed)
    return changed_total


async def delete_removed_connections(
    session: AsyncSession, live: AsyncConnection, user_ids: Sequence[uuid.UUID]
) -> int:
    """After "Disconnect and remove" since the backup: the connection and its platform's activity go again. A
    connection made again later has a new id, so it doesn't keep the old one's activity."""
    ids = select(ConnectedHealthSource.id).where(ConnectedHealthSource.user_id.in_(user_ids))
    still_there = (await live.scalars(ids)).all()
    removed = (
        await session.execute(
            delete(ConnectedHealthSource)
            .where(ConnectedHealthSource.user_id.in_(user_ids), ConnectedHealthSource.id.not_in(still_there))
            .returning(ConnectedHealthSource.user_id, ConnectedHealthSource.platform)
        )
    ).all()
    for table in (ActivityDailySummary, ActivitySession) if removed else ():
        owner = tuple_(table.user_id, table.source_platform)
        await session.execute(delete(table).where(owner.in_([tuple(row) for row in removed])))
    return len(removed)


async def take_live_rows(
    session: AsyncSession, live: AsyncConnection, table: Any, user_ids: Sequence[uuid.UUID]
) -> None:
    """These accounts' rows of `table`, exactly as on the live database."""
    rows = (await live.execute(select(table.__table__).where(table.user_id.in_(user_ids)))).mappings().all()
    await session.execute(delete(table).where(table.user_id.in_(user_ids)))
    if rows:
        await session.execute(table.__table__.insert(), [dict(row) for row in rows])
