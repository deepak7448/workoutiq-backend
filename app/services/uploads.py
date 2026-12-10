"""Photo uploads (ARCHITECTURE §11 and "File uploads"; DECISIONS D-12, D-14): the phone asks for a presigned
PUT, uploads the file straight to storage, then calls complete; the worker runs the shared pipeline
(services/file_checks.py) and keeps only the clean re-encoded copy. Progress photos and the profile photo
are private: read only through 5-minute links made for the owner.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Literal, cast

import structlog
from arq.connections import ArqRedis
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.storage import Storage
from app.core.errors import AppError, field_error
from app.core.messages import ErrorCode, FieldError
from app.core.pagination import KeysetPage, KeysetParams
from app.models.catalogue import MediaUpload
from app.repositories import uploads as repo
from app.repositories import users
from app.schemas.uploads import MAX_PHOTO_BYTES, MB, PhotoUploadRequest, ProgressPhoto, Upload, UploadRequest
from app.services import rate_limit
from app.services.file_checks import CleanImage, FileRefused, checked_image
from app.services.meta import ConfigCache, MetaService
from app.services.users import PHOTO_LINK_TTL_S

log = structlog.get_logger()

Purpose = Literal["progress_photo", "profile_photo"]
PROCESS_UPLOAD_JOB = "process_upload"
# The presigned PUT lives 5 minutes; the staging row an hour (DATA_MODEL media_uploads).
PUT_LINK_TTL_S = 300
UPLOAD_TTL = timedelta(hours=1)
STORED_TYPE = "image/webp"


def job_id(upload_id: uuid.UUID) -> str:
    """One queued check per upload: arq won't queue a second job with the same id."""
    return f"{PROCESS_UPLOAD_JOB}:{upload_id}"


def upload_of(row: MediaUpload, upload_url: str | None = None) -> Upload:
    # Both are signed into the link, so the PUT must send exactly these.
    headers = (
        {"Content-Type": row.declared_type, "Content-Length": str(row.declared_size)} if upload_url else None
    )
    return Upload(
        id=row.id,
        status=row.status,
        upload_url=upload_url,
        upload_headers=headers,
        expires_at=row.expires_at,
        reason=row.reason,
        result=row.result,
    )


class UploadsService:
    def __init__(self, session: AsyncSession, storage: Storage, queue: ArqRedis, meta: MetaService) -> None:
        self.session = session
        self.storage = storage
        self.queue = queue
        self.meta = meta

    async def start(self, user_id: uuid.UUID, purpose: Purpose, request: UploadRequest) -> Upload:
        """A staging row and a presigned PUT bound to the declared type and size."""
        uploads = await self.meta.uploads()
        max_bytes = uploads.photo_max_mb * MB
        if request.size > max_bytes:
            raise field_error("size", FieldError.TOO_LARGE, max=max_bytes)
        if purpose == "progress_photo":
            await self.check_photo_caps(user_id, uploads.max_photos_total)
        upload_id = uuid.uuid4()
        taken_on = request.taken_on.isoformat() if isinstance(request, PhotoUploadRequest) else None
        row = await repo.add_upload(
            self.session,
            id=upload_id,
            user_id=user_id,
            purpose=purpose,
            target_ref={"taken_on": taken_on} if taken_on else {},
            declared_type=request.content_type,
            declared_size=request.size,
            staging_key=f"staging/{upload_id}",
            status="awaiting_upload",
            expires_at=datetime.now(UTC) + UPLOAD_TTL,
        )
        url = await self.storage.presign_put(
            row.staging_key, request.content_type, request.size, PUT_LINK_TTL_S
        )
        await self.session.commit()
        return upload_of(row, url)

    async def check_photo_caps(self, user_id: uuid.UUID, max_photos_total: int) -> None:
        """User decision 2026-12-10: progress photos kept per person (`uploads.max_photos_total` → 422
        `photo_limit_reached`) and new ones per 24 h (`limits.daily.new_photos` → 429). Avatars don't
        count."""
        if await repo.photo_count(self.session, user_id) >= max_photos_total:
            raise AppError(ErrorCode.PHOTO_LIMIT_REACHED)
        new_photos = (await self.meta.limits()).daily.new_photos
        await rate_limit.enforce(self.queue, f"photo_day:{user_id}", new_photos, rate_limit.DAY_S)

    async def complete(self, user_id: uuid.UUID, upload_id: uuid.UUID) -> Upload:
        """Queues the check. A late call marks the upload expired. Calling it again while pending queues the
        check again if it isn't queued (after a worker failure)."""
        row = await self.find(user_id, upload_id, lock=True)
        if row.status == "awaiting_upload" and row.expires_at <= datetime.now(UTC):
            row.status = "expired"
        elif row.status in ("awaiting_upload", "pending"):
            row.status = "pending"
            await self.queue.enqueue_job(PROCESS_UPLOAD_JOB, str(row.id), _job_id=job_id(row.id))
        await self.session.commit()
        return upload_of(row)

    async def get(self, user_id: uuid.UUID, upload_id: uuid.UUID) -> Upload:
        return upload_of(await self.find(user_id, upload_id))

    async def find(self, user_id: uuid.UUID, upload_id: uuid.UUID, lock: bool = False) -> MediaUpload:
        row = await repo.upload(self.session, user_id, upload_id, lock)
        if row is None:
            raise AppError(ErrorCode.NOT_FOUND)
        return row

    async def photos(self, user_id: uuid.UUID, params: KeysetParams) -> KeysetPage[ProgressPhoto]:
        rows = await repo.photos(self.session, user_id, params)
        items = [
            ProgressPhoto(
                id=row.id,
                taken_on=row.taken_on,
                thumb_url=await self.storage.presign_get(row.thumb_object_key, STORED_TYPE, PHOTO_LINK_TTL_S),
                url=await self.storage.presign_get(row.object_key, STORED_TYPE, PHOTO_LINK_TTL_S),
            )
            for row in rows.items
        ]
        return KeysetPage(items=items, next_cursor=rows.next_cursor)

    async def delete_photo(self, user_id: uuid.UUID, photo_id: uuid.UUID) -> None:
        keys = await repo.delete_photo(self.session, user_id, photo_id)
        if keys is None:
            return  # already gone, or not theirs: a sync delete is 204 either way (ARCHITECTURE §7.2)
        # The objects before the commit: if storage fails, the row stays and a retry deletes both.
        await self.storage.delete(*keys)
        await self.session.commit()


async def process_upload(
    session: AsyncSession, storage: Storage, configuration: ConfigCache, upload_id: uuid.UUID
) -> None:
    """The worker's check (`process_upload` job): pending → ready | rejected. Only the re-encoded copy is ever
    kept, at the `image_sizes` in force now (stored images keep theirs). Files are removed only after the
    commit, so a failed commit never leaves a row pointing at a deleted file."""
    row = await repo.upload_for_worker(session, upload_id)
    if row is None or row.status != "pending":
        return  # gone, or already decided by a repeated job
    is_photo = row.purpose == "progress_photo"
    sizes = await MetaService(session, configuration).image_sizes()
    max_side, thumb_side = (sizes.photo_max_side, sizes.thumb_side) if is_photo else (sizes.avatar_side, None)
    replaced: list[str] = []
    try:
        image = await checked_image(
            storage, row.staging_key, MAX_PHOTO_BYTES, max_side, thumb_side, sizes.webp_quality
        )
    except FileRefused as refused:
        row.status, row.reason = "rejected", refused.reason
    else:
        if is_photo:
            row.result = await keep_photo(session, storage, row, image)
        else:
            replaced = await keep_avatar(session, storage, row, image)
            row.result = {}
        row.status = "ready"
    await session.commit()
    await remove_files(storage, row.staging_key, *replaced)


async def give_up(session: AsyncSession, upload_id: uuid.UUID) -> None:
    """After the worker's last try failed (storage or database down): rejected with `upload_failed`, so the
    phone stops waiting and asks again. Its staging file expires with the bucket's lifecycle rule."""
    row = await repo.upload_for_worker(session, upload_id)
    if row is not None and row.status == "pending":
        row.status, row.reason = "rejected", ErrorCode.UPLOAD_FAILED
        await session.commit()


async def remove_files(storage: Storage, *keys: str) -> None:
    """Best effort, after the commit: a staging file left behind expires with the bucket's lifecycle rule
    (`staging/`, 1 day); an old avatar left behind is only unused space."""
    try:
        await storage.delete(*keys)
    except Exception as exc:  # the upload's outcome is already saved
        log.warning("upload_cleanup_failed", error_type=type(exc).__name__)


async def keep_photo(
    session: AsyncSession, storage: Storage, row: MediaUpload, image: CleanImage
) -> dict[str, str]:
    photo_id = uuid.uuid4()
    folder = f"users/{row.user_id}/photos"
    object_key, thumb_key = f"{folder}/{photo_id}.webp", f"{folder}/{photo_id}_thumb.webp"
    await storage.write(object_key, image.data, STORED_TYPE)
    await storage.write(thumb_key, cast(bytes, image.thumb), STORED_TYPE)  # photos always get one
    await repo.add_photo(
        session,
        id=photo_id,
        user_id=row.user_id,
        taken_on=date.fromisoformat(row.target_ref["taken_on"]),
        object_key=object_key,
        thumb_object_key=thumb_key,
        width_px=image.width,
        height_px=image.height,
        size_bytes=len(image.data),
    )
    return {"photo_id": str(photo_id)}


async def keep_avatar(
    session: AsyncSession, storage: Storage, row: MediaUpload, image: CleanImage
) -> list[str]:
    """Returns the replaced avatar's key, to delete after the commit."""
    object_key = f"users/{row.user_id}/avatar/{row.id}.webp"
    await storage.write(object_key, image.data, STORED_TYPE)
    old = await users.set_avatar(session, row.user_id, object_key)
    return [old] if old else []
