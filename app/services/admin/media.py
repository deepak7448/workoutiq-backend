"""The admin's exercise media (API.md §19 `media.*`; DECISIONS D-14, 2026-12-11). An upload goes through the
shared steps (presigned PUT → complete → the worker's check, services/uploads.py); the worker keeps only the
re-encoded copy (images: WebP, services/file_checks.py; videos: MP4, services/video.py) as the slot's next
version. Every version stays in the slot's history; removing only empties the slot.

The files sit in the private bucket; public links for the apps come with the CDN (phase 11), so `url` stays
null meanwhile."""

import asyncio
import hashlib
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, get_args

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, field_error
from app.core.messages import ErrorCode, FieldError
from app.core.pagination import CataloguePage, CatalogueParams
from app.models.catalogue import Exercise, ExerciseMedia, MediaFile, MediaUpload
from app.repositories import admin_content, media
from app.schemas import admin_assets as io
from app.schemas.meta import ImageSizes, Uploads
from app.schemas.uploads import MB, ImageType, Upload
from app.services import audit
from app.services.auth import Caller
from app.services.file_checks import FileRefused, checked_image
from app.services.meta import MetaService
from app.services.uploads import CheckTools, UploadsService, staff_uploader, still_pending
from app.services.video import STORED_TYPE as VIDEO_TYPE
from app.services.video import checked_video

MEDIA_PURPOSES = ("exercise_image", "exercise_video")
IMAGE_TYPE = "image/webp"
EXTENSIONS = {IMAGE_TYPE: "webp", VIDEO_TYPE: "mp4"}


@dataclass(frozen=True)
class CleanFile:
    data: bytes
    content_type: str
    width: int
    height: int
    duration_s: float | None = None


async def catalogue_write(
    session: AsyncSession,
    actor_id: uuid.UUID,
    actor_role: str,
    action: str,
    target_type: str,
    target_id: str,
    version: int | None = None,
    **details: Any,
) -> None:
    """A successful admin write's audit row and a new catalogue version (phones and caches fetch the
    change). The caller commits."""
    await audit.record(
        session,
        actor_user_id=actor_id,
        actor_role=actor_role,
        action=action,
        target_type=target_type,
        target_id=target_id,
        target_version=version,
        details=details,
    )
    await admin_content.bump_catalog_version(session)


def file_view(file: MediaFile) -> io.MediaFileVersion:
    return io.MediaFileVersion(
        version=file.version,
        file_name=file.file_name,
        size_mb=round(file.size_bytes / MB, 2),
        uploaded=file.created_at,
        by=file.uploaded_by,
    )


def slot_view(slot: ExerciseMedia | None) -> io.AdminMediaSlot:
    if slot is None:  # an exercise made in the admin, nothing uploaded yet
        return io.AdminMediaSlot(status="pending", current=None, history=[])
    current = next((file for file in slot.files if file.id == slot.current_file_id), None)
    return io.AdminMediaSlot(
        status=slot.status,
        current=file_view(current) if current else None,
        history=[file_view(file) for file in slot.files if file is not current],
    )


def media_row(row: Exercise) -> io.MediaRow:
    slots = {slot.kind: slot for slot in row.media}
    return io.MediaRow(
        exercise_id=row.key,
        name=row.name,
        exercise_status=row.status,
        media=io.AdminExerciseMedia(image=slot_view(slots.get("image")), video=slot_view(slots.get("video"))),
    )


class AdminMediaService:
    """Builds on the shared upload steps (UploadsService)."""

    def __init__(self, uploads: UploadsService, videos_on: bool) -> None:
        self.uploads = uploads
        self.session = uploads.session
        self.videos_on = videos_on  # Settings.video_uploads_on

    async def rows(self, params: CatalogueParams) -> CataloguePage[io.MediaRow]:
        rows = await media.media_rows(self.session, params)
        return CataloguePage(
            items=[media_row(row) for row in rows.items], next_cursor=rows.next_cursor, total=rows.total
        )

    async def row(self, key: str) -> io.MediaRow:
        row = await media.media_row(self.session, key)
        if row is None:
            raise AppError(ErrorCode.NOT_FOUND)
        return media_row(row)

    async def start_upload(
        self, caller: Caller, key: str, kind: io.MediaKind, body: io.MediaUploadRequest
    ) -> Upload:
        """The type must suit the slot and the size the `uploads` setting; the worker checks the bytes."""
        if kind == "video" and not self.videos_on:
            raise AppError(ErrorCode.VIDEO_UPLOADS_OFF)
        if await media.exercise_id(self.session, key) is None:
            raise AppError(ErrorCode.NOT_FOUND)
        if (body.content_type in get_args(ImageType)) != (kind == "image"):
            raise field_error("content_type", FieldError.FIELD_INVALID)
        limits = await self.uploads.meta.uploads()
        max_bytes = (limits.image_max_mb if kind == "image" else limits.video_max_mb) * MB
        if body.size > max_bytes:
            raise field_error("size", FieldError.TOO_LARGE, max=max_bytes)
        target = {"exercise": key, "kind": kind}
        return await self.uploads.stage(
            caller.user.id, f"exercise_{kind}", body.content_type, body.size, target
        )

    async def remove(self, caller: Caller, key: str, kind: io.MediaKind) -> io.MediaRow:
        exercise = await media.exercise_id(self.session, key)
        if exercise is None:
            raise AppError(ErrorCode.NOT_FOUND)
        slot = await media.locked_slot(self.session, exercise, kind)
        slot.current_file_id, slot.status = None, "pending"
        await catalogue_write(
            self.session, caller.user.id, caller.role, "media.delete", "media", key, kind=kind
        )
        await self.session.commit()
        return await self.row(key)


async def clean_file(tools: CheckTools, row: MediaUpload, limits: Uploads, sizes: ImageSizes) -> CleanFile:
    """The kind's pipeline with the limits in force. Raises FileRefused."""
    storage = tools.storage
    if row.target_ref["kind"] == "video":
        video = await checked_video(
            storage, row.staging_key, limits.video_max_mb * MB, limits.video_max_s, tools.video_encoder
        )
        return CleanFile(video.data, VIDEO_TYPE, video.width, video.height, video.duration_s)
    image = await checked_image(
        storage,
        row.staging_key,
        limits.image_max_mb * MB,
        sizes.photo_max_side,
        None,
        sizes.webp_quality,
        min_side=limits.image_min_px,
    )
    return CleanFile(image.data, IMAGE_TYPE, image.width, image.height)


async def check_media(session: AsyncSession, tools: CheckTools, row: MediaUpload) -> list[str]:
    """The worker's check of an exercise image or video: pending → ready (the slot's next version) |
    rejected (the slot shows `failed` unless it already has a file). Before a file is kept, the uploader
    must still be active staff allowed to upload media, and the exercise still there."""
    key, kind = row.target_ref["exercise"], row.target_ref["kind"]
    meta = MetaService(session, tools.configuration)
    limits, sizes = await meta.uploads(), await meta.image_sizes()
    await session.commit()  # no transaction open during the file check (a video takes minutes)
    try:
        clean = await clean_file(tools, row, limits, sizes)
    except FileRefused as refused:
        if await still_pending(session, row):
            await refuse(session, row, refused.reason)
        return []
    if not await still_pending(session, row):
        return []
    role = await staff_uploader(session, tools.rbac, row, "media")
    exercise = await media.exercise_id(session, key)
    if role is None or exercise is None:
        row.status, row.reason = "rejected", ErrorCode.FORBIDDEN if role is None else ErrorCode.NOT_FOUND
        return []
    slot = await media.locked_slot(session, exercise, kind)
    version = max((file.version for file in slot.files), default=0) + 1
    extension = EXTENSIONS[clean.content_type]
    object_key = f"exercises/{exercise}/{kind}/{uuid.uuid4()}.{extension}"
    await tools.storage.write(object_key, clean.data, clean.content_type)
    file = await media.add_file(
        session,
        exercise_media_id=slot.id,
        version=version,
        bucket="private",
        object_key=object_key,
        file_name=f"{key}_{kind}_v{version}.{extension}",
        content_type=clean.content_type,
        size_bytes=len(clean.data),
        width_px=clean.width,
        height_px=clean.height,
        duration_s=None if clean.duration_s is None else Decimal(f"{clean.duration_s:.2f}"),
        sha256=(await asyncio.to_thread(hashlib.sha256, clean.data)).digest(),
        uploaded_by=row.user_id,
    )
    slot.current_file_id, slot.status = file.id, "ready"
    await catalogue_write(
        session, row.user_id, role, "media.upload", "media", key, kind=kind, version=version
    )
    row.status, row.result = "ready", {"exercise_id": key, "kind": kind, "version": version}
    return []


async def refuse(session: AsyncSession, row: MediaUpload, reason: ErrorCode) -> None:
    """The upload is rejected; an empty slot shows `failed` (a slot with a file keeps it)."""
    row.status, row.reason = "rejected", reason
    exercise = await media.exercise_id(session, row.target_ref["exercise"])
    if exercise is None:
        return
    slot = await media.locked_slot(session, exercise, row.target_ref["kind"])
    if slot.status != "ready":
        slot.status = "failed"
        await admin_content.bump_catalog_version(session)
