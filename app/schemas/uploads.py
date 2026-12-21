"""Uploads (API.md §5 avatar, §11 progress photos, §19 exercise media). Images are sent to the API in one
request. Presigned PUT → complete → checked by the worker stays for videos and for installed apps' photos."""

import uuid
from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from app.core.instants import LoggedDay

MB = 1024 * 1024
# DECISIONS D-14 (user, 2026-12-20): photos up to 5 MB in. The hard ceiling; `uploads.photo_max_mb` (an admin
# setting) may only lower it.
MAX_PHOTO_BYTES = 5 * MB
# DECISIONS D-14 (user, 2026-12-11), admin uploads: the ceilings. The `uploads` setting may only lower the
# sizes and the video length, and only raise the image's smallest side.
ADMIN_IMAGE_MAX_MB = 5
ADMIN_IMAGE_MIN_PX = 600
VIDEO_MAX_MB = 100
VIDEO_MAX_S = 60
# The declared type; the worker checks the bytes against it (services/file_checks.py).
ImageType = Literal["image/jpeg", "image/png", "image/webp"]
VideoType = Literal["video/mp4", "video/webm"]
UploadStatus = Literal["awaiting_upload", "pending", "ready", "rejected", "expired"]


class UploadRequest(BaseModel):
    """No file name: only the file's bytes decide what it is (user rule 2026-12-10)."""

    content_type: ImageType
    size: Annotated[int, Field(ge=1, le=MAX_PHOTO_BYTES)]


class PhotoUploadRequest(UploadRequest):
    # The phone's own id of the photo, the same on every try.
    client_uuid: uuid.UUID
    taken_on: LoggedDay


class Upload(BaseModel):
    id: uuid.UUID
    status: UploadStatus
    # Only while awaiting the file: PUT it there with exactly these headers (the type and size are signed).
    upload_url: str | None = None
    upload_headers: dict[str, str] | None = None
    # None for a photo that is kept.
    expires_at: datetime | None
    # Why it was rejected: `file_type_not_allowed`, `file_too_large`, `file_unreadable`,
    # `file_has_hidden_content`. The apps show `errors.<reason>`.
    reason: str | None = None
    # When ready: `{"photo_id": …}` for a progress photo.
    result: dict[str, Any] | None = None


class ProgressPhoto(BaseModel):
    id: uuid.UUID
    client_uuid: uuid.UUID  # the phone's id; also the one to delete by
    taken_on: date
    # 5-minute links made for the owner only.
    thumb_url: str
    url: str
