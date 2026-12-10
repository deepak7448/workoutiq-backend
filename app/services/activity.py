"""Activity (API.md §9; DECISIONS D-8 option A): daily totals and sessions from the health platform, stored
only while the person's "Save activity to your account" switch is on and only for the types the person allowed
(`connected_health_sources.granted_types`). Kept until the person deletes them (or the account); goals are the
person's own settings and stay when the switch goes off."""

import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, cast

from redis.asyncio import Redis
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, field_error
from app.core.messages import ErrorCode, FieldError
from app.core.pagination import KeysetPage, KeysetParams
from app.models.activity import ActivitySession as SessionRow
from app.models.auth import UserSettings
from app.repositories import activity, users
from app.schemas.activity import (
    GOAL_MAX,
    GRANT_FOR_METRIC,
    SESSIONS_GRANT,
    ActivityGoal,
    ActivityPeriod,
    ActivitySession,
    ActivitySync,
    ActivitySyncResult,
    ActivityTotals,
    ConnectedHealthSource,
    ConnectionList,
    DailySummary,
    DayTotal,
    GoalCreate,
    GoalList,
    GoalUpdate,
    GrantedType,
    Rejected,
    SessionType,
    SessionUpload,
    SyncStatus,
    to_cents,
)
from app.schemas.imports import Platform
from app.services import rate_limit
from app.services.meta import MetaService
from app.services.workouts import local_time, offset_minutes

# Stored metric → its field in a summary.
SUMMARY_FIELD = {
    "steps": "steps",
    "distance": "distance_m",
    "active_energy": "active_energy_kcal",
    "exercise_duration": "active_minutes",
    "sleep_duration": "sleep_minutes",
}
TOTAL_FIELDS = list(ActivityTotals.model_fields)


def day_problem(sent: DayTotal, granted: set[str]) -> ErrorCode | None:
    if not sent.in_range():
        return ErrorCode.OUT_OF_RANGE
    if sent.value is not None and GRANT_FOR_METRIC[sent.metric] not in granted:
        return ErrorCode.NOT_GRANTED
    return None


def session_problem(sent: SessionUpload, granted: set[str], max_duration_s: int) -> ErrorCode | None:
    if not sent.in_range(max_duration_s):
        return ErrorCode.OUT_OF_RANGE
    if SESSIONS_GRANT not in granted:
        return ErrorCode.NOT_GRANTED
    return None


def day_row(user_id: uuid.UUID, platform: str, key: tuple[date, str], value: Decimal) -> dict[str, Any]:
    day, metric = key
    return {"user_id": user_id, "day": day, "metric": metric, "value": value, "source_platform": platform}


def cents_or_none(value: Decimal | None) -> Decimal | None:
    return None if value is None else to_cents(value)


def session_row(user_id: uuid.UUID, platform: str, sent: SessionUpload) -> dict[str, Any]:
    return {
        "user_id": user_id,
        "source_platform": platform,
        "source_record_id": sent.source_record_id,
        "session_type": sent.type,
        "started_at": sent.started_at,
        "tz_offset_min": offset_minutes(sent.started_at),
        "duration_s": sent.duration_s,
        "distance_m": cents_or_none(sent.distance_m),
        "active_energy_kcal": cents_or_none(sent.active_energy_kcal),
        "source_app": sent.source_app,
    }


def session_of(row: SessionRow) -> ActivitySession:
    # The CHECK constraints keep the text columns to the schema's values.
    return ActivitySession(
        id=row.id,
        source_platform=cast(Platform, row.source_platform),
        source_record_id=row.source_record_id,
        type=cast(SessionType, row.session_type),
        started_at=local_time(row.started_at, row.tz_offset_min),
        duration_s=row.duration_s,
        distance_m=row.distance_m,  # Decimal: a JSON number
        active_energy_kcal=row.active_energy_kcal,
        source_app=row.source_app,
    )


def total(values: list[Any]) -> Any:
    """The sum of the days that have data; None when none has (never 0 for "no data")."""
    present = [value for value in values if value is not None]
    return sum(present) if present else None


def last_day_of_month(first: date) -> date:
    return (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)


class ActivityService:
    def __init__(self, session: AsyncSession, redis: Redis, meta: MetaService) -> None:
        self.session = session
        self.redis = redis
        self.meta = meta

    async def require_switch_on(self, user_id: uuid.UUID) -> None:
        """Under a share lock until commit, so switching off waits for this write and then deletes it too."""
        if not await users.switch_is_on(self.session, user_id, UserSettings.activity_to_account):
            raise AppError(ErrorCode.ACTIVITY_SYNC_OFF)

    # --- sync ---

    async def sync(self, user_id: uuid.UUID, upload: ActivitySync) -> ActivitySyncResult:
        """Bad rows are rejected one by one (`out_of_range`, `not_granted`); the rest are stored. The same day
        and metric, or the same session, sent again replaces it (a repeat in one body: the last one wins).
        Deletions (`value: null`, `deleted_sessions`) need no permission: they only remove a stored copy."""
        await self.require_switch_on(user_id)
        limits = await self.meta.limits()
        granted = await activity.granted_types(self.session, user_id, upload.platform)
        rejected: list[Rejected] = []
        days: dict[tuple[date, str], Decimal | None] = {}
        for index, sent_day in enumerate(upload.days):
            if code := day_problem(sent_day, granted):
                rejected.append(Rejected(kind="day", index=index, code=code))
                continue
            days[(sent_day.day, sent_day.metric)] = sent_day.stored_value()
        sessions: dict[str, dict[str, Any]] = {}
        for index, sent in enumerate(upload.sessions):
            if code := session_problem(sent, granted, limits.workout.max_duration_s):
                rejected.append(Rejected(kind="session", index=index, code=code))
                continue
            sessions[sent.source_record_id] = session_row(user_id, upload.platform, sent)
        if not (days or sessions or upload.deleted_sessions):
            # Nothing to store or delete: it doesn't count as an upload.
            return ActivitySyncResult(accepted=0, unchanged=0, deleted=0, rejected=rejected)
        await rate_limit.count_health_upload(self.redis, user_id, limits.daily.health_uploads)

        saved = [
            day_row(user_id, upload.platform, key, value) for key, value in days.items() if value is not None
        ]
        accepted = await activity.upsert_days(self.session, saved)
        new_flags = await activity.upsert_sessions(self.session, list(sessions.values()))
        accepted += len(new_flags)
        # Checked before commit, so a refused sync (429) stores nothing.
        await rate_limit.count_new_sessions(
            self.redis, user_id, sum(new_flags), limits.daily.new_activity_sessions
        )
        no_data = [key for key, value in days.items() if value is None]
        deleted = await activity.delete_days(self.session, user_id, upload.platform, no_data)
        deleted += await activity.delete_sessions(
            self.session, user_id, upload.platform, upload.deleted_sessions
        )
        if granted:
            await activity.mark_synced(self.session, user_id, upload.platform)
        await self.session.commit()
        sent_rows = len(upload.days) + len(upload.sessions) + len(upload.deleted_sessions)
        unchanged = sent_rows - len(rejected) - accepted - deleted
        return ActivitySyncResult(accepted=accepted, unchanged=unchanged, deleted=deleted, rejected=rejected)

    async def sync_status(self, user_id: uuid.UUID) -> SyncStatus:
        return SyncStatus(platforms=(await self.connections(user_id)).items)

    # --- summaries ---

    async def summary(self, user_id: uuid.UUID, first: date, last: date) -> ActivityPeriod:
        """Every day in [first, last] (the person's local days) and the totals over the days with data."""
        values: dict[date, dict[str, Any]] = defaultdict(dict)
        sources: dict[date, set[str]] = defaultdict(set)
        for day, metric, value, platform in await activity.day_totals(self.session, user_id, first, last):
            values[day][SUMMARY_FIELD[metric]] = value
            sources[day].add(platform)
        for day, count, seconds in await activity.session_days(self.session, user_id, first, last):
            values[day] |= {"session_count": count, "session_minutes": round(seconds / 60, 2)}
        days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
        summaries = [
            DailySummary(
                day=day,
                sources=sorted(sources[day]),
                **{field: values[day].get(field) for field in TOTAL_FIELDS},
            )
            for day in days
        ]
        totals = {field: total([values[day].get(field) for day in days]) for field in TOTAL_FIELDS}
        return ActivityPeriod(first_day=first, last_day=last, days=summaries, totals=ActivityTotals(**totals))

    async def daily(self, user_id: uuid.UUID, day: date) -> DailySummary:
        return (await self.summary(user_id, day, day)).days[0]

    async def weekly(self, user_id: uuid.UUID, week_start: date) -> ActivityPeriod:
        return await self.summary(user_id, week_start, week_start + timedelta(days=6))

    async def monthly(self, user_id: uuid.UUID, first: date) -> ActivityPeriod:
        return await self.summary(user_id, first, last_day_of_month(first))

    async def sessions(
        self,
        user_id: uuid.UUID,
        params: KeysetParams,
        session_type: SessionType | None,
        start: datetime | None,
        end: datetime | None,
    ) -> KeysetPage[ActivitySession]:
        rows = await activity.sessions_page(self.session, user_id, params, session_type, start, end)
        return KeysetPage(items=[session_of(row) for row in rows.items], next_cursor=rows.next_cursor)

    # --- connections ---

    async def connections(self, user_id: uuid.UUID) -> ConnectionList:
        rows = await activity.connections(self.session, user_id)
        return ConnectionList(items=[ConnectedHealthSource.model_validate(row) for row in rows])

    async def connect(
        self, user_id: uuid.UUID, platform: Platform, granted: list[GrantedType]
    ) -> ConnectedHealthSource:
        """Records what the person allowed (ARCHITECTURE §18): uploads of anything else are rejected. The
        upsert locks the row like a disconnect does, after the switch's share lock (same lock order)."""
        await self.require_switch_on(user_id)
        row = await activity.connect(self.session, user_id, platform, sorted(set(granted)))
        await self.session.commit()
        return ConnectedHealthSource.model_validate(row)

    async def disconnect(self, user_id: uuid.UUID, source_id: uuid.UUID, delete_data: bool) -> None:
        """Activity spec §10.6. With `delete_data`, the platform's days and sessions go with the connection;
        without, they stay and nothing more is accepted from it. Already gone (or not the caller's): nothing
        to do, like every sync DELETE. The row lock makes a sync in flight finish first, then go too."""
        row = await activity.connection_for_update(self.session, user_id, source_id)
        if row is None:
            return
        if delete_data:
            await activity.delete_platform_data(self.session, user_id, row.platform)
            await self.session.delete(row)
        else:
            row.status, row.granted_types = "disconnected", []
        await self.session.commit()

    async def delete_data(self, user_id: uuid.UUID) -> None:
        """Activity spec §10.7: every day total and session; goals and connections stay."""
        await activity.delete_data(self.session, user_id)
        await self.session.commit()

    # --- goals ---

    async def goals(self, user_id: uuid.UUID) -> GoalList:
        rows = await activity.goals(self.session, user_id)
        return GoalList(items=[ActivityGoal.model_validate(row) for row in rows])

    async def set_goal(self, user_id: uuid.UUID, goal: GoalCreate) -> tuple[ActivityGoal, bool]:
        """Creates the active goal for (metric, period) or replaces its target, so a repeat is harmless.
        Returns the goal and whether it was new."""
        row, created = await activity.set_goal(self.session, user_id, goal.metric, goal.period, goal.target)
        await self.session.commit()
        return ActivityGoal.model_validate(row), created

    async def update_goal(self, user_id: uuid.UUID, goal_id: uuid.UUID, changes: GoalUpdate) -> ActivityGoal:
        row = await activity.goal_for_update(self.session, user_id, goal_id)
        if row is None:
            raise AppError(ErrorCode.NOT_FOUND)
        most = GOAL_MAX[(row.metric, row.period)]
        if changes.target is not None and changes.target > most:
            raise field_error("target", FieldError.TOO_LARGE, max=most)
        for field, value in changes.model_dump(exclude_none=True).items():
            setattr(row, field, value)
        try:
            await self.session.flush()
        except IntegrityError:  # turned back on while another goal for the same metric and period is active
            await self.session.rollback()
            raise AppError(ErrorCode.CONFLICT, details={"active": "taken"}) from None
        await self.session.commit()
        return ActivityGoal.model_validate(row)
