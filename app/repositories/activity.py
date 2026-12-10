"""Activity rows, always scoped to the owner's `user_id`."""

import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from fastapi_pagination.ext.sqlalchemy import apaginate
from sqlalchemy import (
    Boolean,
    ColumnElement,
    Date,
    Integer,
    Interval,
    Row,
    cast,
    delete,
    exists,
    func,
    literal_column,
    select,
    text,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.instants import MAX_OFFSET
from app.core.pagination import KeysetPage, KeysetParams
from app.models.activity import ActivityDailySummary, ActivityGoal, ActivitySession, ConnectedHealthSource
from app.models.imports import ImportedWorkout

# A session's day is the person's local day: its start in the offset the phone sent.
LOCAL_DAY = cast(
    func.timezone(
        "UTC",
        ActivitySession.started_at
        + ActivitySession.tz_offset_min * literal_column("interval '1 minute'", Interval),
    ),
    Date,
).label("day")
# The same health record uploaded as an imported workout counts in History, so not again here (activity
# spec §9, DATA_MODEL §7).
NOT_AN_IMPORT = ~exists().where(
    ImportedWorkout.user_id == ActivitySession.user_id,
    ImportedWorkout.source_platform == ActivitySession.source_platform,
    ImportedWorkout.source_record_id == ActivitySession.source_record_id,
)
CHANGED: ColumnElement[int] = literal_column("1", Integer)
# In RETURNING of an upsert: true for a new row, false for an updated one (Postgres sets xmax on update).
INSERTED: ColumnElement[bool] = literal_column("xmax = 0", Boolean)


# --- connections ---


async def connections(session: AsyncSession, user_id: uuid.UUID) -> Sequence[ConnectedHealthSource]:
    query = (
        select(ConnectedHealthSource)
        .where(ConnectedHealthSource.user_id == user_id)
        .order_by(ConnectedHealthSource.platform)
    )
    return (await session.scalars(query)).all()


async def connection_for_update(
    session: AsyncSession, user_id: uuid.UUID, source_id: uuid.UUID
) -> ConnectedHealthSource | None:
    """Locked until commit, so a disconnect waits for a sync in flight from that platform (granted_types)."""
    query = (
        select(ConnectedHealthSource)
        .where(ConnectedHealthSource.user_id == user_id, ConnectedHealthSource.id == source_id)
        .with_for_update()
    )
    return await session.scalar(query)


async def connect(
    session: AsyncSession, user_id: uuid.UUID, platform: str, granted_types: list[str]
) -> ConnectedHealthSource:
    values = {"status": "connected", "granted_types": granted_types}
    new = insert(ConnectedHealthSource).values(user_id=user_id, platform=platform, **values)
    query = (
        new.on_conflict_do_update(
            index_elements=["user_id", "platform"], set_={**values, "updated_at": func.now()}
        )
        .returning(ConnectedHealthSource)
        .execution_options(populate_existing=True)
    )
    return (await session.scalars(query)).one()


async def granted_types(session: AsyncSession, user_id: uuid.UUID, platform: str) -> set[str]:
    """What the person allowed on `platform`; nothing when it isn't connected (a disconnect empties it).
    The row stays locked until commit, so a disconnect waits for this upload and then deletes it too. FOR NO
    KEY UPDATE, not FOR SHARE: the sync later updates this row (`mark_synced`), and two syncs holding share
    locks would deadlock upgrading them; this way the person's syncs from one platform take turns. Lock order
    everywhere: user_settings, then this row."""
    query = (
        select(ConnectedHealthSource.granted_types)
        .where(ConnectedHealthSource.user_id == user_id, ConnectedHealthSource.platform == platform)
        .with_for_update(key_share=True)
    )
    return set(await session.scalar(query) or ())


async def mark_synced(session: AsyncSession, user_id: uuid.UUID, platform: str) -> None:
    await session.execute(
        update(ConnectedHealthSource)
        .where(ConnectedHealthSource.user_id == user_id, ConnectedHealthSource.platform == platform)
        .values(last_sync_at=func.now(), updated_at=func.now())
    )


# --- uploads: one statement per table, counting only rows that changed ---


async def upsert_days(session: AsyncSession, rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    new = insert(ActivityDailySummary).values(rows)
    query = new.on_conflict_do_update(
        index_elements=["user_id", "day", "metric"],
        set_={
            "value": new.excluded.value,
            "source_platform": new.excluded.source_platform,
            "updated_at": func.now(),
        },
        where=tuple_(ActivityDailySummary.value, ActivityDailySummary.source_platform).is_distinct_from(
            tuple_(new.excluded.value, new.excluded.source_platform)
        ),
    ).returning(CHANGED)
    return len((await session.execute(query)).all())


SESSION_FIELDS = (
    "session_type",
    "started_at",
    "tz_offset_min",
    "duration_s",
    "distance_m",
    "active_energy_kcal",
    "source_app",
)


async def upsert_sessions(session: AsyncSession, rows: list[dict[str, Any]]) -> list[bool]:
    """One flag per new or changed session: True when it is new."""
    if not rows:
        return []
    new = insert(ActivitySession).values(rows)
    stored = [getattr(ActivitySession, field) for field in SESSION_FIELDS]
    sent = [getattr(new.excluded, field) for field in SESSION_FIELDS]
    query = new.on_conflict_do_update(
        index_elements=["user_id", "source_platform", "source_record_id"],
        set_={**dict(zip(SESSION_FIELDS, sent, strict=True)), "updated_at": func.now()},
        where=tuple_(*stored).is_distinct_from(tuple_(*sent)),
    ).returning(INSERTED)
    return list((await session.scalars(query)).all())


async def delete_days(
    session: AsyncSession, user_id: uuid.UUID, platform: str, keys: list[tuple[date, str]]
) -> int:
    """The (day, metric) rows this platform sent, now "no data" on the phone. Returns how many went."""
    if not keys:
        return 0
    query = (
        delete(ActivityDailySummary)
        .where(
            ActivityDailySummary.user_id == user_id,
            ActivityDailySummary.source_platform == platform,
            tuple_(ActivityDailySummary.day, ActivityDailySummary.metric).in_(keys),
        )
        .returning(CHANGED)
    )
    return len((await session.execute(query)).all())


async def delete_sessions(
    session: AsyncSession, user_id: uuid.UUID, platform: str, record_ids: list[str]
) -> int:
    if not record_ids:
        return 0
    query = (
        delete(ActivitySession)
        .where(
            ActivitySession.user_id == user_id,
            ActivitySession.source_platform == platform,
            ActivitySession.source_record_id.in_(record_ids),
        )
        .returning(CHANGED)
    )
    return len((await session.execute(query)).all())


# --- reads ---


async def day_totals(
    session: AsyncSession, user_id: uuid.UUID, first: date, last: date
) -> Sequence[Row[date, str, Decimal, str]]:
    query = select(
        ActivityDailySummary.day,
        ActivityDailySummary.metric,
        ActivityDailySummary.value,
        ActivityDailySummary.source_platform,
    ).where(ActivityDailySummary.user_id == user_id, ActivityDailySummary.day.between(first, last))
    return (await session.execute(query)).all()


async def session_days(
    session: AsyncSession, user_id: uuid.UUID, first: date, last: date
) -> Sequence[Row[date, int, int]]:
    """(local day, sessions, seconds) for the days in [first, last] that have sessions. The UTC window is
    widened by the largest offset so the index finds every session whose local day is in range."""
    window_start = datetime.combine(first, time(), UTC) - MAX_OFFSET
    window_end = datetime.combine(last + timedelta(days=1), time(), UTC) + MAX_OFFSET
    query = (
        select(LOCAL_DAY, func.count(), func.sum(ActivitySession.duration_s))
        .where(
            ActivitySession.user_id == user_id,
            ActivitySession.started_at >= window_start,
            ActivitySession.started_at < window_end,
            LOCAL_DAY.between(first, last),
            NOT_AN_IMPORT,
        )
        .group_by(LOCAL_DAY)
    )
    return (await session.execute(query)).all()


async def sessions_page(
    session: AsyncSession,
    user_id: uuid.UUID,
    params: KeysetParams,
    session_type: str | None,
    start: datetime | None,
    end: datetime | None,
) -> KeysetPage[ActivitySession]:
    """Newest first, keyset-paged on (started_at, id); `start` inclusive, `end` exclusive."""
    query = select(ActivitySession).where(ActivitySession.user_id == user_id)
    if session_type:
        query = query.where(ActivitySession.session_type == session_type)
    if start:
        query = query.where(ActivitySession.started_at >= start)
    if end:
        query = query.where(ActivitySession.started_at < end)
    query = query.order_by(ActivitySession.started_at.desc(), ActivitySession.id.desc())
    result: KeysetPage[ActivitySession] = await apaginate(session, query, params)
    return result


# --- deletes ---


async def delete_platform_data(session: AsyncSession, user_id: uuid.UUID, platform: str) -> None:
    await session.execute(
        delete(ActivityDailySummary).where(
            ActivityDailySummary.user_id == user_id, ActivityDailySummary.source_platform == platform
        )
    )
    await session.execute(
        delete(ActivitySession).where(
            ActivitySession.user_id == user_id, ActivitySession.source_platform == platform
        )
    )


async def delete_data(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Every day total and session; goals and connections stay."""
    await session.execute(delete(ActivityDailySummary).where(ActivityDailySummary.user_id == user_id))
    await session.execute(delete(ActivitySession).where(ActivitySession.user_id == user_id))


async def delete_saved(session: AsyncSession, user_id: uuid.UUID) -> None:
    """The switch turned off: everything activity except the goals (the person's own settings)."""
    await delete_data(session, user_id)
    await session.execute(delete(ConnectedHealthSource).where(ConnectedHealthSource.user_id == user_id))


# --- goals ---


async def goals(session: AsyncSession, user_id: uuid.UUID) -> Sequence[ActivityGoal]:
    query = (
        select(ActivityGoal)
        .where(ActivityGoal.user_id == user_id)
        .order_by(ActivityGoal.created_at.desc(), ActivityGoal.id.desc())
    )
    return (await session.scalars(query)).all()


async def set_goal(
    session: AsyncSession, user_id: uuid.UUID, metric: str, period: str, target: int
) -> tuple[ActivityGoal, bool]:
    """Creates the active goal for (metric, period), or sets the target of the one there. Returns (goal,
    created)."""
    new = insert(ActivityGoal).values(user_id=user_id, metric=metric, period=period, target=target)
    query = (
        new.on_conflict_do_update(
            index_elements=["user_id", "metric", "period"],
            index_where=text("active"),
            set_={"target": target, "updated_at": func.now()},
        )
        .returning(ActivityGoal, INSERTED)
        .execution_options(populate_existing=True)
    )
    goal, created = (await session.execute(query)).one()
    return goal, created


async def goal_for_update(
    session: AsyncSession, user_id: uuid.UUID, goal_id: uuid.UUID
) -> ActivityGoal | None:
    query = (
        select(ActivityGoal)
        .where(ActivityGoal.user_id == user_id, ActivityGoal.id == goal_id)
        .with_for_update()
    )
    return await session.scalar(query)
