"""The phone's workout sync and history reads (API.md §4.1 C1 to C3, §4.5). Sync writes answer only 2xx, 401,
403, 413, 422, 429 and 5xx (never 404 or 409), which the phone's SyncApi maps to its outcomes."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, Query, Request, Response

from app.api.deps import (
    ClientIp,
    CurrentUser,
    MetaServiceDep,
    RedisDep,
    WorkoutsServiceDep,
    current_user,
    rate_limit,
    sync_limit,
)
from app.api.idempotency import apply_once, forget, workout_lock
from app.core.instants import Instant
from app.core.pagination import KeysetPage, KeysetParams
from app.schemas.workouts import (
    MAX_FLAT_SETS,
    FlatSetUpload,
    SyncedSets,
    Workout,
    WorkoutSummary,
    WorkoutUpload,
)
from app.services.rate_limit import DAY_S

# A whole workout can pass 1 MB (60 exercises x 100 sets); ARCHITECTURE §17 gives sync 5 MB.
SYNC_MAX_BODY_BYTES = 5_000_000
SYNC_PREFIX = "/api/v1/workouts"

router = APIRouter(
    prefix=SYNC_PREFIX,
    tags=["workouts"],
    dependencies=[Depends(current_user)],
    max_body_size=SYNC_MAX_BODY_BYTES,
)


async def check_daily_limit(request: Request, redis: RedisDep, ip: ClientIp, meta: MetaServiceDep) -> None:
    """User decision 2026-12-10: a cap on workout writes (C1 + C2) per person in any 24 h, configured as
    `limits.daily.workouts`."""
    limit = (await meta.limits()).daily.workouts
    await rate_limit("sync_day", limit, DAY_S)(request, redis, ip)


daily_limit = Depends(check_daily_limit)
# ARCHITECTURE §9: other reads 300 / min.
read_limit = rate_limit("workouts", 300, 60)
# Whole workouts are heavy to build, and one account's large ones slow the process for everyone.
full_read_limit = rate_limit("full_workouts", 60, 60)


async def list_limit(request: Request, redis: RedisDep, ip: ClientIp) -> None:
    limit = full_read_limit if request.query_params.get("include") else read_limit
    await limit(request, redis, ip)


def json_response(body: Workout | SyncedSets, status: int = 200) -> Response:
    return Response(body.model_dump_json(), status_code=status, media_type="application/json")


@router.put(
    "/{client_uuid}",
    status_code=200,
    response_model=Workout,
    dependencies=[sync_limit, daily_limit],
    responses={201: {"model": Workout, "description": "New"}},
)
async def upload_workout(
    client_uuid: uuid.UUID,
    body: WorkoutUpload,
    request: Request,
    caller: CurrentUser,
    workouts: WorkoutsServiceDep,
    redis: RedisDep,
) -> Response:
    """C1: create or replace. 201 when new, 200 when it existed (same or edited)."""
    user_id = caller.user.id

    async def run() -> Response:
        workout, created = await workouts.upload(user_id, client_uuid, body)
        return json_response(workout, 201 if created else 200)

    async def replay() -> Response | None:
        workout = await workouts.find(user_id, client_uuid)
        return json_response(workout) if workout else None

    async with workout_lock(redis, user_id, client_uuid):
        return await apply_once(redis, user_id, client_uuid, "workout", await request.body(), run, replay)


@router.put(
    "/{client_uuid}/sets", status_code=200, response_model=SyncedSets, dependencies=[sync_limit, daily_limit]
)
async def upload_sets(
    client_uuid: uuid.UUID,
    body: Annotated[list[FlatSetUpload], Body(max_length=MAX_FLAT_SETS)],
    request: Request,
    caller: CurrentUser,
    workouts: WorkoutsServiceDep,
    redis: RedisDep,
) -> Response:
    """C2: every set of the workout, reconciled by set client_uuid."""
    user_id = caller.user.id

    async def run() -> Response:
        return json_response(await workouts.upload_sets(user_id, client_uuid, body))

    async def replay() -> Response | None:
        synced = await workouts.synced_sets(user_id, client_uuid)
        return json_response(synced) if synced else None

    async with workout_lock(redis, user_id, client_uuid):
        return await apply_once(redis, user_id, client_uuid, "sets", await request.body(), run, replay)


@router.delete("/{client_uuid}", status_code=204, dependencies=[sync_limit])
async def delete_workout(
    client_uuid: uuid.UUID, caller: CurrentUser, workouts: WorkoutsServiceDep, redis: RedisDep
) -> Response:
    """C3: 204 also when it is already gone. A delete is cheap and idempotent, so it is never replayed."""
    async with workout_lock(redis, caller.user.id, client_uuid):
        await workouts.delete(caller.user.id, client_uuid)
        await forget(redis, caller.user.id, client_uuid)
    return Response(status_code=204)


@router.get("", status_code=200, dependencies=[Depends(list_limit)])
async def list_workouts(
    caller: CurrentUser,
    workouts: WorkoutsServiceDep,
    page: Annotated[KeysetParams, Depends()],
    start: Annotated[Instant | None, Query(alias="from")] = None,
    end: Annotated[Instant | None, Query(alias="to")] = None,
    include: Annotated[Literal["sets"] | None, Query()] = None,
) -> KeysetPage[WorkoutSummary] | KeysetPage[Workout]:
    """History, newest first. `from` is inclusive and `to` exclusive, on started_at. `include=sets`: whole
    workouts with sets and heart rate, at most 50 a page, without the imported ones."""
    if include:
        return await workouts.full_history(caller.user.id, page, start, end)
    return await workouts.history(caller.user.id, page, start, end)


@router.get("/{client_uuid}", status_code=200, dependencies=[Depends(full_read_limit)])
async def get_workout(client_uuid: uuid.UUID, caller: CurrentUser, workouts: WorkoutsServiceDep) -> Workout:
    """404 when it isn't the caller's."""
    return await workouts.get(caller.user.id, client_uuid)
