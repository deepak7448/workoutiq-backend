"""Body measurements, progress photos and the shared upload steps (API.md §11). Photos are private: only
5-minute links made for the owner (ARCHITECTURE §11)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Response

from app.api.deps import (
    IMAGE_BODY,
    CurrentUser,
    FileBody,
    IdempotencyKey,
    MeasurementsServiceDep,
    RedisDep,
    UploadsServiceDep,
    current_user,
    personal_reads,
    sync_limit,
)
from app.api.idempotency import remember_key, stored_status
from app.core.instants import Day, LoggedDay
from app.core.pagination import KeysetPage, KeysetParams
from app.schemas.measurements import BodyMeasurement, MeasurementUpload
from app.schemas.uploads import MAX_PHOTO_BYTES, PhotoUploadRequest, ProgressPhoto, Upload

router = APIRouter(prefix="/api/v1", tags=["progress"], dependencies=[Depends(current_user)])


@router.get("/measurements", dependencies=[personal_reads])
async def list_measurements(
    caller: CurrentUser,
    measurements: MeasurementsServiceDep,
    page: Annotated[KeysetParams, Depends()],
    start: Annotated[Day | None, Query(alias="from")] = None,
    end: Annotated[Day | None, Query(alias="to")] = None,
) -> KeysetPage[BodyMeasurement]:
    """Newest first."""
    return await measurements.page(caller.user.id, page, start, end)


@router.post(
    "/measurements",
    status_code=201,
    responses={200: {"model": BodyMeasurement, "description": "That day existed: updated"}},
    dependencies=[sync_limit],
)
async def save_measurement(
    body: MeasurementUpload,
    idempotency_key: IdempotencyKey,
    caller: CurrentUser,
    measurements: MeasurementsServiceDep,
    redis: RedisDep,
    response: Response,
) -> BodyMeasurement:
    """One row per day: a new day → 201; an existing one → 200, changing only the fields sent (null clears
    one). At least one value is needed. A replay (same key and body) writes nothing: the day as stored now,
    with the first answer's status."""
    body_json = body.model_dump_json(exclude_unset=True)
    status = await stored_status(redis, caller.user.id, "measurements", idempotency_key, body_json)
    if status is not None and (stored := await measurements.get(caller.user.id, body.measured_on)):
        response.status_code = status
        return stored
    measurement, created = await measurements.save(caller.user.id, body)
    response.status_code = 201 if created else 200
    await remember_key(
        redis, caller.user.id, "measurements", idempotency_key, body_json, response.status_code
    )
    return measurement


@router.delete("/measurements/{measured_on}", status_code=204, dependencies=[sync_limit])
async def delete_measurement(
    measured_on: Annotated[LoggedDay, Path()], caller: CurrentUser, measurements: MeasurementsServiceDep
) -> None:
    """204 also when already gone."""
    await measurements.delete(caller.user.id, measured_on)


@router.put(
    "/progress-photos/{client_uuid}",
    max_body_size=MAX_PHOTO_BYTES,
    openapi_extra=IMAGE_BODY,
    dependencies=[sync_limit],
)
async def put_photo(
    client_uuid: uuid.UUID,
    taken_on: Annotated[LoggedDay, Query()],
    body: FileBody,
    caller: CurrentUser,
    uploads: UploadsServiceDep,
) -> Upload:
    """The image file is the body. Checked before the answer: `ready`, or 422 with why it is refused. Safe to
    repeat with the phone's id of the photo."""
    return await uploads.put_photo(caller.user.id, client_uuid, taken_on, body)


@router.post(
    "/progress-photos/uploads",
    status_code=201,
    responses={200: {"model": Upload, "description": "Started before: its status now, or a fresh link"}},
    dependencies=[sync_limit],
)
async def start_photo_upload(
    body: PhotoUploadRequest, caller: CurrentUser, uploads: UploadsServiceDep, response: Response
) -> Upload:
    """For installed apps (new ones send the file with PUT above): PUT it to `upload_url` with
    `upload_headers`, then `POST /v1/uploads/{id}/complete`. Safe to
    repeat with the same `client_uuid`: `ready` when the photo is kept, `pending` while it is checked."""
    upload, is_new = await uploads.start_photo(caller.user.id, body)
    response.status_code = 201 if is_new else 200
    return upload


@router.get("/progress-photos", dependencies=[personal_reads])
async def list_photos(
    caller: CurrentUser, uploads: UploadsServiceDep, page: Annotated[KeysetParams, Depends()]
) -> KeysetPage[ProgressPhoto]:
    """Newest first. The links last 5 minutes."""
    return await uploads.photos(caller.user.id, page)


@router.delete("/progress-photos/{client_uuid}", status_code=204, dependencies=[sync_limit])
async def delete_photo(client_uuid: uuid.UUID, caller: CurrentUser, uploads: UploadsServiceDep) -> None:
    """By the phone's id. Deletes the stored files too, and stops an upload still running. 204 also when there
    is nothing."""
    await uploads.delete_photo(caller.user.id, client_uuid)


@router.post("/uploads/{upload_id}/complete", status_code=202, dependencies=[sync_limit])
async def complete_upload(upload_id: uuid.UUID, caller: CurrentUser, uploads: UploadsServiceDep) -> Upload:
    """After the PUT: the file is checked in the background; poll `GET /v1/uploads/{id}`."""
    return await uploads.complete(caller.user.id, upload_id)


@router.get("/uploads/{upload_id}", dependencies=[personal_reads])
async def get_upload(upload_id: uuid.UUID, caller: CurrentUser, uploads: UploadsServiceDep) -> Upload:
    return await uploads.get(caller.user.id, upload_id)
