"""The admin's exercise media (API.md §19 `media.*`): an image is sent in one request; a video goes
presigned PUT → complete → poll. Only the re-encoded file is kept, as the slot's next version."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Path, Query

from app.api.deps import (
    IMAGE_BODY,
    AdminMediaServiceDep,
    CurrentUser,
    FileBody,
    PathKey,
    UploadsServiceDep,
    admin_access,
)
from app.core.pagination import AdminPage
from app.schemas.admin_assets import MediaKind, MediaList, MediaRow, MediaSummary, VideoUploadRequest
from app.schemas.uploads import ADMIN_IMAGE_MAX_MB, MB, Upload
from app.services.admin.media import MEDIA_PURPOSES

router = APIRouter(prefix="/api/v1/admin/media", tags=["admin"])

Kind = Annotated[MediaKind, Path()]


@router.get("", dependencies=admin_access("media", "view"))
async def list_media(
    media: AdminMediaServiceDep, query: Annotated[MediaList, Query()]
) -> AdminPage[MediaRow]:
    """Every live exercise's image and video slots, by exercise name unless sorted."""
    return await media.rows(query)


@router.get("/summary", dependencies=admin_access("media", "view"))  # before `/{exercise_id}`
async def media_summary(media: AdminMediaServiceDep) -> MediaSummary:
    """Counts for the page's tiles: the listed exercises, and those whose image / video is ready."""
    return await media.summary()


@router.get("/{exercise_id}", dependencies=admin_access("media", "view"))
async def get_media(exercise_id: PathKey, media: AdminMediaServiceDep) -> MediaRow:
    return await media.row(exercise_id)


@router.put(
    "/{exercise_id}/image",
    max_body_size=ADMIN_IMAGE_MAX_MB * MB,
    openapi_extra=IMAGE_BODY,
    dependencies=admin_access("media", "create"),
)
async def put_image(
    exercise_id: PathKey, body: FileBody, media: AdminMediaServiceDep, caller: CurrentUser
) -> MediaRow:
    """The image file is the body. Checked before the answer: 422 with why it is refused, and the slot shows
    `failed` unless it already had a file."""
    return await media.put_image(caller, exercise_id, body)


@router.post("/{exercise_id}/video/uploads", status_code=201, dependencies=admin_access("media", "create"))
async def start_video_upload(
    exercise_id: PathKey, body: VideoUploadRequest, media: AdminMediaServiceDep, caller: CurrentUser
) -> Upload:
    """PUT the file to `upload_url` with `upload_headers`, then `POST /v1/admin/media/uploads/{id}/complete`.
    422 `size` over the `uploads` setting."""
    return await media.start_video(caller, exercise_id, body)


@router.post("/uploads/{upload_id}/complete", status_code=202, dependencies=admin_access("media", "create"))
async def complete_upload(upload_id: uuid.UUID, uploads: UploadsServiceDep, caller: CurrentUser) -> Upload:
    """The file is checked in the background; poll `GET /v1/admin/media/uploads/{id}`."""
    return await uploads.complete(caller.user.id, upload_id, MEDIA_PURPOSES)


@router.get("/uploads/{upload_id}", dependencies=admin_access("media", "create"))
async def get_upload(upload_id: uuid.UUID, uploads: UploadsServiceDep, caller: CurrentUser) -> Upload:
    """`ready`: `result` = `{exercise_id, kind, version}`; `rejected`: `reason`, and the slot shows `failed`
    unless it already had a file."""
    return await uploads.get(caller.user.id, upload_id, MEDIA_PURPOSES)


@router.delete("/{exercise_id}/{kind}", dependencies=admin_access("media", "delete"))
async def remove_media(
    exercise_id: PathKey, kind: Kind, media: AdminMediaServiceDep, caller: CurrentUser
) -> MediaRow:
    """The slot goes back to pending; its files stay in its history."""
    return await media.remove(caller, exercise_id, kind)
