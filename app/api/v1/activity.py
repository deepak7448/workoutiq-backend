"""Activity and health connections (API.md §9; DECISIONS D-8 option A). Writes need the person's "Save
activity to your account" switch on (422 `activity_sync_off`); goals are the person's own settings and
don't."""

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from app.api.deps import ActivityServiceDep, CurrentUser, current_user, rate_limit, sync_limit
from app.core.instants import Day, Instant
from app.core.pagination import KeysetPage, KeysetParams
from app.schemas.activity import (
    ActivityGoal,
    ActivityPeriod,
    ActivitySession,
    ActivitySync,
    ActivitySyncResult,
    ConnectedHealthSource,
    ConnectionList,
    DailySummary,
    GoalCreate,
    GoalList,
    GoalUpdate,
    HealthConnectionUpdate,
    SessionType,
    SyncStatus,
)
from app.schemas.imports import Platform

router = APIRouter(prefix="/api/v1", tags=["activity"], dependencies=[Depends(current_user)])
# ARCHITECTURE §9: other reads 300 / min. The sync also counts toward the daily health cap, in the service.
read_limit = Depends(rate_limit("activity", 300, 60))
MONTH_PATTERN = r"^20[0-9]{2}-(0[1-9]|1[0-2])$"


@router.post("/activity/sync", status_code=200, dependencies=[sync_limit])
async def sync(body: ActivitySync, caller: CurrentUser, activity: ActivityServiceDep) -> ActivitySyncResult:
    """Day totals and sessions; a repeat replaces, never duplicates. A row of a type the person didn't allow
    comes back in `rejected`."""
    return await activity.sync(caller.user.id, body)


@router.get("/activity/sync/status", status_code=200, dependencies=[read_limit])
async def sync_status(caller: CurrentUser, activity: ActivityServiceDep) -> SyncStatus:
    return await activity.sync_status(caller.user.id)


@router.get("/activity/daily-summary", status_code=200, dependencies=[read_limit])
async def daily_summary(day: Day, caller: CurrentUser, activity: ActivityServiceDep) -> DailySummary:
    """`day` is the person's local day. A field is null when there is no data, never 0."""
    return await activity.daily(caller.user.id, day)


@router.get("/activity/weekly-summary", status_code=200, dependencies=[read_limit])
async def weekly_summary(
    week_start: Day, caller: CurrentUser, activity: ActivityServiceDep
) -> ActivityPeriod:
    """Seven local days from `week_start` (any weekday: the phone picks where its week starts)."""
    return await activity.weekly(caller.user.id, week_start)


@router.get("/activity/monthly-summary", status_code=200, dependencies=[read_limit])
async def monthly_summary(
    month: Annotated[str, Query(pattern=MONTH_PATTERN)], caller: CurrentUser, activity: ActivityServiceDep
) -> ActivityPeriod:
    """`month` = YYYY-MM."""
    return await activity.monthly(caller.user.id, date.fromisoformat(f"{month}-01"))


@router.get("/activity/sessions", status_code=200, dependencies=[read_limit])
async def list_sessions(
    caller: CurrentUser,
    activity: ActivityServiceDep,
    page: Annotated[KeysetParams, Depends()],
    session_type: Annotated[SessionType | None, Query(alias="type")] = None,
    start: Annotated[Instant | None, Query(alias="from")] = None,
    end: Annotated[Instant | None, Query(alias="to")] = None,
) -> KeysetPage[ActivitySession]:
    """Newest first; `from` inclusive, `to` exclusive."""
    return await activity.sessions(caller.user.id, page, session_type, start, end)


@router.delete("/activity/imported-data", status_code=204, dependencies=[sync_limit])
async def delete_imported_data(caller: CurrentUser, activity: ActivityServiceDep) -> Response:
    """Every day total and session; goals and connections stay. 204 also when there were none."""
    await activity.delete_data(caller.user.id)
    return Response(status_code=204)


@router.get("/activity/goals", status_code=200, dependencies=[read_limit])
async def list_goals(caller: CurrentUser, activity: ActivityServiceDep) -> GoalList:
    return await activity.goals(caller.user.id)


@router.post(
    "/activity/goals",
    status_code=201,
    dependencies=[sync_limit],
    responses={200: {"model": ActivityGoal, "description": "Replaced the active goal's target"}},
)
async def set_goal(
    body: GoalCreate, response: Response, caller: CurrentUser, activity: ActivityServiceDep
) -> ActivityGoal:
    """One active goal per metric and period: 201 when new, 200 when it replaced the target."""
    goal, created = await activity.set_goal(caller.user.id, body)
    if not created:
        response.status_code = 200
    return goal


@router.patch("/activity/goals/{goal_id}", status_code=200, dependencies=[sync_limit])
async def update_goal(
    goal_id: uuid.UUID, body: GoalUpdate, caller: CurrentUser, activity: ActivityServiceDep
) -> ActivityGoal:
    """404 when it isn't the caller's; 409 `conflict` when turning it on while another is active."""
    return await activity.update_goal(caller.user.id, goal_id, body)


@router.get("/health-connections", status_code=200, dependencies=[read_limit])
async def list_connections(caller: CurrentUser, activity: ActivityServiceDep) -> ConnectionList:
    return await activity.connections(caller.user.id)


@router.put("/health-connections/{platform}", status_code=200, dependencies=[sync_limit])
async def connect(
    platform: Platform, body: HealthConnectionUpdate, caller: CurrentUser, activity: ActivityServiceDep
) -> ConnectedHealthSource:
    """What the person allowed in the health app; replaces the earlier list."""
    return await activity.connect(caller.user.id, platform, body.granted_types)


@router.delete("/health-connections/{source_id}", status_code=204, dependencies=[sync_limit])
async def disconnect(
    source_id: uuid.UUID, caller: CurrentUser, activity: ActivityServiceDep, delete_data: bool = False
) -> Response:
    """404 when it isn't the caller's. `delete_data=true` also deletes that platform's days and sessions."""
    await activity.disconnect(caller.user.id, source_id, delete_data)
    return Response(status_code=204)
