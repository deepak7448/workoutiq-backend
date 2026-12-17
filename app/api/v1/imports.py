"""Workouts imported from the health app (API.md §4.1 C5, C9, C10; §4.5). Like every sync write, these answer
only 2xx, 401, 403, 413, 422, 429 and 5xx, which the phone's SyncApi maps to its outcomes."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Response

from app.api.deps import CurrentUser, ImportsServiceDep, current_user, rate_limit, sync_limit
from app.core.pagination import KeysetPage, KeysetParams
from app.schemas.imports import RECORD_ID_PATTERN, ImportedUpload, ImportedWorkout, Platform

router = APIRouter(prefix="/api/v1", tags=["imports"], dependencies=[Depends(current_user)])
RecordId = Annotated[str, Path(pattern=RECORD_ID_PATTERN)]
# C9 also counts toward the daily health cap, in the service, once the body is valid.
read_limit = Depends(rate_limit("imports", 300, 60))


@router.put(
    "/imported-workouts/{platform}/{source_record_id}",
    status_code=200,
    dependencies=[sync_limit],
    responses={201: {"model": ImportedWorkout, "description": "New"}},
)
async def upload_import(
    platform: Platform,
    source_record_id: RecordId,
    body: ImportedUpload,
    response: Response,
    caller: CurrentUser,
    imports: ImportsServiceDep,
) -> ImportedWorkout:
    """C9: create or replace. 201 when new, 200 when it existed (same or edited)."""
    imported, created = await imports.upload(caller.user.id, platform, source_record_id, body)
    if created:
        response.status_code = 201
    return imported


@router.delete("/imported-workouts/{platform}/{source_record_id}", status_code=204, dependencies=[sync_limit])
async def delete_import(
    platform: Platform, source_record_id: RecordId, caller: CurrentUser, imports: ImportsServiceDep
) -> Response:
    """C10: one import, its note and merge choice, and the heart rate that came from it. 204 also when it is
    already gone."""
    await imports.delete_one(caller.user.id, platform, source_record_id)
    return Response(status_code=204)


@router.get("/imported-workouts", status_code=200, dependencies=[read_limit])
async def list_imports(
    caller: CurrentUser, imports: ImportsServiceDep, page: Annotated[KeysetParams, Depends()]
) -> KeysetPage[ImportedWorkout]:
    """Newest first, including ones waiting for a duplicate choice."""
    return await imports.list(caller.user.id, page)


@router.delete("/me/imported-workouts", status_code=204, dependencies=[sync_limit])
async def delete_imports(caller: CurrentUser, imports: ImportsServiceDep) -> Response:
    """C5: the imports, their notes and merge choices, and the heart rate merged from them. 204 also when
    there were none."""
    await imports.delete_all(caller.user.id)
    return Response(status_code=204)
