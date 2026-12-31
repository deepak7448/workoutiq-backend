"""The admin's exercise media (API.md §19 `media.*`; DECISIONS D-14, 2026-12-11). An image is sent in
one request and checked in memory (services/file_checks.py); a video goes through the staged steps (presigned
PUT → complete → the worker's check, services/uploads.py and video.py). Only the re-encoded copy (WebP, MP4)
is kept, as the slot's next version. Every version stays in the slot's history; removing only empties the
slot.

The files sit in the private bucket; public links for the apps come with the CDN (phase 11), so `url` stays
null meanwhile."""

import asyncio
import hashlib
import uuid
from collections.abc import AsyncIterable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.storage import Storage, error_code
from app.core.errors import AppError, field_error
from app.core.messages import ErrorCode, FieldError
from app.core.pagination import AdminPage
from app.core.permissions import Matrix
from app.models.catalogue import Exercise, ExerciseMedia, MediaFile, MediaUpload
from app.repositories import admin_content, media
from app.schemas import admin_assets as io
from app.schemas.uploads import MB, Upload
from app.services import audit
from app.services.auth import Caller
from app.services.file_checks import FileRefused, checked_image
from app.services.image_body import image_slot, read_image
from app.services.meta import MetaService
from app.services.uploads import CheckTools, UploadsService, remove_files, staff_uploader, still_pending
from app.services.video import STORED_TYPE as VIDEO_TYPE
from app.services.video import checked_video

log = structlog.get_logger()

MEDIA_PURPOSES = ("exercise_video",)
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


def slot_view(slot: ExerciseMedia | None, preview_url: str | None = None) -> io.AdminMediaSlot:
    if slot is None:  # an exercise made in the admin, nothing uploaded yet
        return io.AdminMediaSlot(status="pending", current=None, history=[])
    current = next((file for file in slot.files if file.id == slot.current_file_id), None)
    return io.AdminMediaSlot(
        status=slot.status,
        current=file_view(current) if current else None,
        history=[file_view(file) for file in slot.files if file is not current],
        preview_url=preview_url,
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

    def __init__(self, uploads: UploadsService, rbac: Matrix, videos_on: bool) -> None:
        self.uploads = uploads
        self.session = uploads.session
        self.rbac = rbac
        self.videos_on = videos_on  # Settings.video_uploads_on

    async def rows(self, params: io.MediaList) -> AdminPage[io.MediaRow]:
        page = await media.media_rows(self.session, params)
        return page.with_items([media_row(row) for row in page.items])

    async def summary(self) -> io.MediaSummary:
        total, images_ready, videos_ready = await media.media_summary(self.session)
        return io.MediaSummary(total=total, images_ready=images_ready, videos_ready=videos_ready)

    async def row(self, key: str) -> io.MediaRow:
        row = await media.media_row(self.session, key)
        if row is None:
            raise AppError(ErrorCode.NOT_FOUND)
        slots = {slot.kind: slot for slot in row.media}

        async def signed_slot(kind: io.MediaKind) -> io.AdminMediaSlot:
            slot = slots.get(kind)
            current = next((f for f in slot.files if f.id == slot.current_file_id), None) if slot else None
            url = (
                await self.uploads.storage.presign_get(current.object_key, current.content_type, 3600)
                if current
                else None
            )
            return slot_view(slot, preview_url=url)

        return io.MediaRow(
            exercise_id=row.key,
            name=row.name,
            exercise_status=row.status,
            media=io.AdminExerciseMedia(image=await signed_slot("image"), video=await signed_slot("video")),
        )

    async def put_image(self, caller: Caller, key: str, body: AsyncIterable[bytes]) -> io.MediaRow:
        with image_slot(caller.user.id):
            if await media.exercise_id(self.session, key) is None:
                raise AppError(ErrorCode.NOT_FOUND)
            limits, sizes = await self.uploads.meta.uploads(), await self.uploads.meta.image_sizes()
            await self.session.commit()  # no connection or transaction held while the file comes in
            storage, uploader = self.uploads.storage, caller.user.id
            try:
                data = await read_image(body, limits.image_max_mb * MB)
                image = await checked_image(
                    data, sizes.photo_max_side, None, sizes.webp_quality, min_side=limits.image_min_px
                )
            except FileRefused as refused:
                if await staff_uploader(self.session, self.rbac, uploader, "media"):
                    await mark_failed(self.session, key, "image")
                await self.session.commit()
                raise AppError(refused.reason) from None
            clean = CleanFile(image.data, IMAGE_TYPE, image.width, image.height)
            try:
                await keep_file(self.session, storage, self.rbac, uploader, key, "image", clean)
            except AppError:
                raise
            except Exception as exc:
                log.warning("upload_not_stored", error_type=type(exc).__name__, storage_error=error_code(exc))
                raise AppError(ErrorCode.UPLOAD_FAILED) from None
            await self.session.commit()
        return await self.row(key)

    async def start_video(self, caller: Caller, key: str, body: io.VideoUploadRequest) -> Upload:
        """The size must suit the `uploads` setting; the worker checks the bytes."""
        if not self.videos_on:
            raise AppError(ErrorCode.VIDEO_UPLOADS_OFF)
        if await media.exercise_id(self.session, key) is None:
            raise AppError(ErrorCode.NOT_FOUND)
        max_bytes = (await self.uploads.meta.uploads()).video_max_mb * MB
        if body.size > max_bytes:
            raise field_error("size", FieldError.TOO_LARGE, max=max_bytes)
        return await self.uploads.stage(
            caller.user.id, "exercise_video", body.content_type, body.size, {"exercise": key, "kind": "video"}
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


async def check_video(session: AsyncSession, tools: CheckTools, row: MediaUpload) -> list[str]:
    """The worker's check of an exercise video: pending → ready (the slot's next version) | rejected (the
    slot shows `failed` unless it already has a file)."""
    limits = await MetaService(session, tools.configuration).uploads()
    await session.commit()  # no transaction open during the file check, which takes minutes
    max_bytes = limits.video_max_mb * MB
    try:
        video = await checked_video(
            tools.storage, row.staging_key, max_bytes, limits.video_max_s, tools.video_encoder
        )
    except FileRefused as refused:
        if await still_pending(session, row.id):
            await refuse(session, row, refused.reason)
        return []
    if not await still_pending(session, row.id):
        return []
    clean = CleanFile(video.data, VIDEO_TYPE, video.width, video.height, video.duration_s)
    key = row.target_ref["exercise"]
    try:
        version = await keep_file(session, tools.storage, tools.rbac, row.user_id, key, "video", clean)
    except AppError as refusal:
        row.status, row.reason = "rejected", refusal.code
        return []
    row.status, row.result = "ready", {"exercise_id": key, "kind": "video", "version": version}
    return []


async def keep_file(
    session: AsyncSession,
    storage: Storage,
    rbac: Matrix,
    user_id: uuid.UUID,
    key: str,
    kind: io.MediaKind,
    clean: CleanFile,
) -> int:
    """Stores a checked file as the slot's next version, which it returns; the caller commits. Before that,
    the uploader must still be active staff allowed to upload media (403), and the exercise still there
    (404)."""
    role = await staff_uploader(session, rbac, user_id, "media")
    if role is None:
        raise AppError(ErrorCode.FORBIDDEN)
    exercise = await media.exercise_id(session, key)
    if exercise is None:
        raise AppError(ErrorCode.NOT_FOUND)
    slot = await media.locked_slot(session, exercise, kind)
    version = max((file.version for file in slot.files), default=0) + 1
    extension = EXTENSIONS[clean.content_type]
    object_key = f"exercises/{exercise}/{kind}/{uuid.uuid4()}.{extension}"
    await storage.write(object_key, clean.data, clean.content_type)
    try:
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
            uploaded_by=user_id,
        )
        slot.current_file_id, slot.status = file.id, "ready"
        await catalogue_write(
            session, user_id, role, "media.upload", "media", key, kind=kind, version=version
        )
    except Exception:
        await remove_files(storage, object_key)
        raise
    return version


async def refuse(session: AsyncSession, row: MediaUpload, reason: ErrorCode) -> None:
    row.status, row.reason = "rejected", reason
    await mark_failed(session, row.target_ref["exercise"], "video")


# How a purpose's upload is rejected when its check can't finish (the others only mark the row).
REFUSALS = {"exercise_video": refuse}


async def mark_failed(session: AsyncSession, key: str, kind: io.MediaKind) -> None:
    """After a refused file: an empty slot shows `failed` (a slot with a file keeps it)."""
    exercise = await media.exercise_id(session, key)
    if exercise is None:
        return
    slot = await media.locked_slot(session, exercise, kind)
    if slot.status != "ready":
        slot.status = "failed"
        await admin_content.bump_catalog_version(session)
