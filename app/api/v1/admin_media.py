"""The admin's exercise media (API.md §19 `media.*`): uploads go presigned PUT → complete → poll, as for
photos; the worker keeps only the re-encoded file as the slot's next version."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Path

from app.api.deps import AdminMediaServiceDep, CurrentUser, Page, PathKey, UploadsServiceDep, admin_access
from app.core.pagination import CataloguePage
from app.schemas.admin_assets import MediaKind, MediaRow, MediaUploadRequest
from app.schemas.uploads import Upload
from app.services.admin.media import MEDIA_PURPOSES

router = APIRouter(prefix="/api/v1/admin/media", tags=["admin"])

Kind = Annotated[MediaKind, Path()]


@router.get("", dependencies=admin_access("media", "view"))
async def list_media(media: AdminMediaServiceDep, page: Page) -> CataloguePage[MediaRow]:
    """Every live exercise's image and video slots, by exercise name."""
    return await media.rows(page)


@router.get("/{exercise_id}", dependencies=admin_access("media", "view"))
async def get_media(exercise_id: PathKey, media: AdminMediaServiceDep) -> MediaRow:
    return await media.row(exercise_id)


@router.post("/{exercise_id}/{kind}/uploads", status_code=201, dependencies=admin_access("media", "create"))
async def start_upload(
    exercise_id: PathKey,
    kind: Kind,
    body: MediaUploadRequest,
    media: AdminMediaServiceDep,
    caller: CurrentUser,
) -> Upload:
    """PUT the file to `upload_url` with `upload_headers`, then `POST /v1/admin/media/uploads/{id}/complete`.
    422 `content_type` when the type doesn't suit the slot, `size` over the `uploads` setting."""
    return await media.start_upload(caller, exercise_id, kind, body)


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
