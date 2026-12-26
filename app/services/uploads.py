"""Uploads (ARCHITECTURE §11 and "File uploads"; DECISIONS D-12, D-14). A photo is sent to the API in one
request, goes through the shared pipeline (services/file_checks.py) in memory, and only the clean re-encoded
copy is stored. Progress photos and the profile photo are private, read only through 5-minute links made for
the owner.

The staged steps (a presigned PUT into `staging/`, complete, the worker's check) stay for installed apps that
send photos that way (pending.md) and for admin videos (services/admin/media.py).
"""

import uuid
from collections.abc import AsyncIterable, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast

import httpx
import structlog
from arq.connections import ArqRedis
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.storage import Storage, error_code
from app.core.errors import AppError, field_error
from app.core.messages import ErrorCode, FieldError
from app.core.pagination import KeysetPage, KeysetParams
from app.core.permissions import Matrix, can
from app.models.catalogue import MediaUpload
from app.repositories import uploads as repo
from app.repositories import users
from app.schemas.uploads import MAX_PHOTO_BYTES, MB, PhotoUploadRequest, ProgressPhoto, Upload, UploadRequest
from app.services import rate_limit
from app.services.file_checks import CleanImage, FileRefused, checked_image, read_upload
from app.services.image_body import image_slot, read_image
from app.services.meta import ConfigCache, MetaService
from app.services.users import PHOTO_LINK_TTL_S

log = structlog.get_logger()

PHOTO_PURPOSES = ("progress_photo", "profile_photo")
PROCESS_UPLOAD_JOB = "process_upload"
# Videos are checked by a worker of their own, one at a time (ARCHITECTURE §10): an encode takes minutes and a
# CPU, and must not hold up photo checks or progress rebuilds.
VIDEO_QUEUE = "arq:video"
# The presigned PUT lives 5 minutes; the staging row an hour (DATA_MODEL media_uploads).
PUT_LINK_TTL_S = 300
UPLOAD_TTL = timedelta(hours=1)
STORED_TYPE = "image/webp"
# Photo uploads started (avatar and progress photos) per person: a bound on storage work.
PHOTO_STARTS_PER_HOUR = 20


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


def photo_keys(user_id: uuid.UUID, client_uuid: uuid.UUID) -> tuple[str, str]:
    """Where a photo and its thumbnail go: fixed by the photo, so a new try writes over what a failed one left
    and a delete always finds it."""
    folder = f"users/{user_id}/photos"
    return f"{folder}/{client_uuid}.webp", f"{folder}/{client_uuid}_thumb.webp"


def kept_photo(photo_id: uuid.UUID) -> Upload:
    return Upload(id=photo_id, status="ready", expires_at=None, result={"photo_id": str(photo_id)})


class UploadsService:
    def __init__(self, session: AsyncSession, storage: Storage, queue: ArqRedis, meta: MetaService) -> None:
        self.session = session
        self.storage = storage
        self.queue = queue
        self.meta = meta

    async def put_photo(
        self, user_id: uuid.UUID, client_uuid: uuid.UUID, taken_on: date, body: AsyncIterable[bytes]
    ) -> Upload:
        """The phone's `client_uuid` is the photo: sent again, it says it is kept. Takes over from a try that
        didn't end (its answer was lost, or it was staged), which then can't keep the photo any more."""
        with image_slot(user_id):
            await repo.lock_photo(self.session, user_id, client_uuid)
            # Before looking for the photo: this waits for a try that is saving it right now.
            row = await repo.photo_upload(self.session, user_id, client_uuid)
            photo_id = await repo.photo_id(self.session, user_id, client_uuid)
            if photo_id is not None:
                return kept_photo(photo_id)
            running = row is not None and row.status in ("awaiting_upload", "pending")
            await self.check_photo_caps(user_id, count_day=not running)
            staging_key = await repo.delete_photo_upload(self.session, user_id, client_uuid)
            target_ref = {"taken_on": taken_on.isoformat()}
            new = await self.begin(user_id, "progress_photo", target_ref, client_uuid)
            if staging_key:
                await remove_files(self.storage, staging_key)
            await self.check_and_keep(new, body)
            return kept_photo(new.id)

    async def put_avatar(self, user_id: uuid.UUID, body: AsyncIterable[bytes]) -> Upload:
        """The photo chosen last wins: earlier tries that still run can't set it any more."""
        with image_slot(user_id):
            await self.count_start(user_id)
            await repo.lock_photo(self.session, user_id, "avatar")
            cancelled = await repo.delete_avatar_uploads(self.session, user_id)
            row = await self.begin(user_id, "profile_photo", {})
            await remove_files(self.storage, *cancelled)
            await self.check_and_keep(row, body)
            return Upload(id=row.id, status="ready", expires_at=None, result={})

    async def begin(
        self,
        user_id: uuid.UUID,
        purpose: str,
        target_ref: dict[str, Any],
        client_uuid: uuid.UUID | None = None,
    ) -> MediaUpload:
        """A row from before the file comes in until it is stored: deleting the photo meanwhile deletes
        it, and then nothing is kept."""
        row = await repo.add_upload(
            self.session,
            id=uuid.uuid4(),
            user_id=user_id,
            client_uuid=client_uuid,
            purpose=purpose,
            target_ref=target_ref,
            declared_type="",
            declared_size=0,
            staging_key="",
            status="pending",
            expires_at=datetime.now(UTC) + UPLOAD_TTL,
        )
        await self.session.commit()
        return row

    async def check_and_keep(self, row: MediaUpload, body: AsyncIterable[bytes]) -> None:
        """Reads and checks the file, stores the clean copy and ends the upload, or raises why not (nothing is
        stored then)."""
        upload_id = row.id
        max_bytes = (await self.meta.uploads()).photo_max_mb * MB
        size = await photo_size(self.meta, row.purpose)
        await self.session.commit()  # no connection held while a slow phone sends, or during the check
        try:
            data = await read_image(body, max_bytes)
            image = await checked_image(data, size.max_side, size.thumb_side, size.quality)
        except FileRefused as refused:
            await repo.delete_upload(self.session, upload_id)
            await self.session.commit()
            raise AppError(refused.reason) from None
        if not await still_pending(self.session, upload_id):
            raise AppError(ErrorCode.UPLOAD_FAILED)  # deleted, or sent again, meanwhile
        new_files = stored_keys(row)
        try:
            replaced = await keep_image(self.session, self.storage, row, image)
            await repo.delete_upload(self.session, upload_id)
        except Exception as exc:
            log.warning("upload_not_stored", error_type=type(exc).__name__, storage_error=error_code(exc))
            await self.drop_files(upload_id, new_files)
            raise AppError(ErrorCode.UPLOAD_FAILED) from None
        await self.session.commit()
        await remove_files(self.storage, *replaced)

    async def drop_files(self, upload_id: uuid.UUID, keys: list[str]) -> None:
        """After a failed save, only while the upload is still this one: a newer try writes the same files. If
        the database doesn't answer they stay, and the next try writes over them."""
        try:
            await self.session.rollback()
            if await still_pending(self.session, upload_id):
                await remove_files(self.storage, *keys)
        except SQLAlchemyError as exc:
            log.warning("files_left", error_type=type(exc).__name__)

    async def start_avatar(self, user_id: uuid.UUID, request: UploadRequest) -> Upload:
        """Cancels the person's earlier avatar uploads, so the photo chosen last wins. Deleting them waits for
        a worker that is saving one; the new photo then replaces it."""
        await self.check_size(request)
        await self.count_start(user_id)
        await repo.lock_photo(self.session, user_id, "avatar")
        cancelled = await repo.delete_avatar_uploads(self.session, user_id)
        upload = await self.stage(user_id, "profile_photo", request.content_type, request.size, {})
        await remove_files(self.storage, *cancelled)
        return upload

    async def start_photo(self, user_id: uuid.UUID, request: PhotoUploadRequest) -> tuple[Upload, bool]:
        """The upload, and whether it is a new one. The phone's `client_uuid` is the photo: starting it again
        says it is kept, or gives the running upload with a fresh link, and only a new upload counts against
        the limits."""
        await repo.lock_photo(self.session, user_id, request.client_uuid)
        # Before looking for the photo: this waits for a worker that is saving it right now.
        row = await repo.photo_upload(self.session, user_id, request.client_uuid)
        photo_id = await repo.photo_id(self.session, user_id, request.client_uuid)
        if photo_id is not None:
            return kept_photo(photo_id), False
        if row is not None and row.status == "pending" and row.staging_key:
            return upload_of(row), False

        await self.check_size(request)
        target_ref = {"taken_on": request.taken_on.isoformat()}
        if row is not None and row.status == "awaiting_upload":
            row.target_ref = target_ref
            row.declared_type, row.declared_size = request.content_type, request.size
            row.expires_at = datetime.now(UTC) + UPLOAD_TTL
            return await self.with_link(row), False

        await self.check_photo_caps(user_id)
        if row is not None:
            # Rejected or expired. A new row rather than this one again: the ended check may still be
            # deleting its staging file.
            await self.session.delete(row)
            await self.session.flush()
        upload = await self.stage(
            user_id, "progress_photo", request.content_type, request.size, target_ref, request.client_uuid
        )
        return upload, True

    async def check_size(self, request: UploadRequest) -> None:
        max_bytes = (await self.meta.uploads()).photo_max_mb * MB
        if request.size > max_bytes:
            raise field_error("size", FieldError.TOO_LARGE, max=max_bytes)

    async def count_start(self, user_id: uuid.UUID) -> None:
        await rate_limit.enforce(self.queue, f"photos:{user_id}", PHOTO_STARTS_PER_HOUR, 3600)

    async def stage(
        self,
        user_id: uuid.UUID,
        purpose: str,
        content_type: str,
        size: int,
        target_ref: dict[str, Any],
        client_uuid: uuid.UUID | None = None,
    ) -> Upload:
        """A staging row and a presigned PUT bound to the declared type and size (limits checked by the
        caller)."""
        upload_id = uuid.uuid4()
        row = await repo.add_upload(
            self.session,
            id=upload_id,
            user_id=user_id,
            client_uuid=client_uuid,
            purpose=purpose,
            target_ref=target_ref,
            declared_type=content_type,
            declared_size=size,
            staging_key=f"staging/{upload_id}",
            status="awaiting_upload",
            expires_at=datetime.now(UTC) + UPLOAD_TTL,
        )
        return await self.with_link(row)

    async def with_link(self, row: MediaUpload) -> Upload:
        url = await self.storage.presign_put(
            row.staging_key, row.declared_type, row.declared_size, PUT_LINK_TTL_S
        )
        await self.session.commit()
        return upload_of(row, url)

    async def check_photo_caps(self, user_id: uuid.UUID, count_day: bool = True) -> None:
        """For a new upload. User decision 2026-12-10: progress photos kept per person
        (`uploads.max_photos_total` → 422 `photo_limit_reached`) and new ones per 24 h
        (`limits.daily.new_photos` → 429). Avatars don't count. `count_day`: not for one sent again before it
        ended, which was counted."""
        if await repo.photo_count(self.session, user_id) >= (await self.meta.uploads()).max_photos_total:
            raise AppError(ErrorCode.PHOTO_LIMIT_REACHED)
        await self.count_start(user_id)
        if count_day:
            new_photos = (await self.meta.limits()).daily.new_photos
            await rate_limit.enforce(self.queue, f"photo_day:{user_id}", new_photos, rate_limit.DAY_S)

    async def complete(
        self, user_id: uuid.UUID, upload_id: uuid.UUID, purposes: Sequence[str] = PHOTO_PURPOSES
    ) -> Upload:
        """Queues the check. A late call marks the upload expired. Calling it again while pending queues the
        check again if it isn't queued (after a worker failure). Only the person's own uploads of these
        purposes (each route serves its own: photos, admin media)."""
        row = await self.find(user_id, upload_id, purposes, lock=True)
        if row.status == "awaiting_upload" and row.expires_at <= datetime.now(UTC):
            row.status = "expired"
        elif row.status in ("awaiting_upload", "pending"):
            row.status = "pending"
            queue = VIDEO_QUEUE if row.purpose == "exercise_video" else None  # None: the default queue
            await self.queue.enqueue_job(
                PROCESS_UPLOAD_JOB, str(row.id), _job_id=job_id(row.id), _queue_name=queue
            )
        await self.session.commit()
        return upload_of(row)

    async def get(
        self, user_id: uuid.UUID, upload_id: uuid.UUID, purposes: Sequence[str] = PHOTO_PURPOSES
    ) -> Upload:
        return upload_of(await self.find(user_id, upload_id, purposes))

    async def find(
        self, user_id: uuid.UUID, upload_id: uuid.UUID, purposes: Sequence[str], lock: bool = False
    ) -> MediaUpload:
        row = await repo.upload(self.session, user_id, upload_id, purposes, lock)
        if row is None:
            raise AppError(ErrorCode.NOT_FOUND)
        return row

    async def photos(self, user_id: uuid.UUID, params: KeysetParams) -> KeysetPage[ProgressPhoto]:
        rows = await repo.photos(self.session, user_id, params)
        items = [
            ProgressPhoto(
                id=row.id,
                client_uuid=row.client_uuid,
                taken_on=row.taken_on,
                thumb_url=await self.storage.presign_get(row.thumb_object_key, STORED_TYPE, PHOTO_LINK_TTL_S),
                url=await self.storage.presign_get(row.object_key, STORED_TYPE, PHOTO_LINK_TTL_S),
            )
            for row in rows.items
        ]
        return KeysetPage(items=items, next_cursor=rows.next_cursor)

    async def delete_photo(self, user_id: uuid.UUID, client_uuid: uuid.UUID) -> None:
        """Also while its upload runs. The upload first: this waits for a worker that is saving the photo, so
        the photo is then there to delete; and without its upload no later `complete` or check can keep one.
        The lock keeps a new start of the photo, whose files have the same names, until this is done."""
        await repo.lock_photo(self.session, user_id, client_uuid)
        staging_key = await repo.delete_photo_upload(self.session, user_id, client_uuid)
        row_keys = await repo.delete_photo(self.session, user_id, client_uuid)
        # With no row too: a failed upload may have left a file. The objects before the commit: if storage
        # fails, the rows stay and a retry deletes everything.
        keys = {*photo_keys(user_id, client_uuid), *(row_keys or ())}
        if staging_key is not None:
            keys.add(staging_key)
        await self.storage.delete(*keys)
        await self.session.commit()


@dataclass(frozen=True)
class CheckTools:
    """What the worker's checks use besides the database session."""

    storage: Storage
    configuration: ConfigCache
    rbac: Matrix
    # The video encoder's container (staging, prod); None = ffmpeg runs in the worker (dev, test).
    video_encoder: httpx.AsyncClient | None = None


async def upload_to_check(session: AsyncSession, upload_id: uuid.UUID) -> MediaUpload | None:
    """The worker's row, read without a lock; None when gone or already decided by a repeated job."""
    row = await repo.upload_for_worker(session, upload_id, lock=False)
    return row if row is not None and row.status == "pending" else None


async def still_pending(session: AsyncSession, upload_id: uuid.UUID) -> bool:
    """After the file check, which runs with no transaction open: locks the row until the commit and
    re-reads it. False when another run decided it meanwhile."""
    fresh = await repo.upload_for_worker(session, upload_id, lock=True)
    return fresh is not None and fresh.status == "pending"


async def staff_uploader(session: AsyncSession, rbac: Matrix, user_id: uuid.UUID, area: str) -> str | None:
    """The uploader's staff role while they are active and may still upload to `area`; else None (user
    decision 2026-12-11: a file from someone who lost access is dropped)."""
    role = await users.active_staff_role(session, user_id)
    return role if role is not None and can(rbac, role, area, "create") else None


@dataclass(frozen=True)
class PhotoSize:
    max_side: int
    thumb_side: int | None
    quality: int


async def photo_size(meta: MetaService, purpose: str) -> PhotoSize:
    """The `image_sizes` in force now (stored images keep theirs)."""
    sizes = await meta.image_sizes()
    if purpose == "progress_photo":
        return PhotoSize(sizes.photo_max_side, sizes.thumb_side, sizes.webp_quality)
    return PhotoSize(sizes.avatar_side, None, sizes.webp_quality)


async def check_photo(session: AsyncSession, tools: CheckTools, row: MediaUpload) -> list[str]:
    """A progress or profile photo: pending → ready | rejected. Only the re-encoded copy is ever kept.
    Returns the replaced avatar's key, to delete after the commit."""
    size = await photo_size(MetaService(session, tools.configuration), row.purpose)
    await session.commit()  # no transaction open during the file check
    try:
        original = await read_upload(tools.storage, row.staging_key, MAX_PHOTO_BYTES)
        image = await checked_image(original, size.max_side, size.thumb_side, size.quality)
    except FileRefused as refused:
        if await still_pending(session, row.id):
            row.status, row.reason = "rejected", refused.reason
        return []
    if not await still_pending(session, row.id):
        return []
    row.status = "ready"
    row.result = {"photo_id": str(row.id)} if row.purpose == "progress_photo" else {}
    return await keep_image(session, tools.storage, row, image)


Refuse = Callable[[AsyncSession, MediaUpload, ErrorCode], Awaitable[None]]


async def reject(session: AsyncSession, row: MediaUpload, reason: ErrorCode) -> None:
    row.status, row.reason = "rejected", reason


async def give_up(session: AsyncSession, upload_id: uuid.UUID, refusals: Mapping[str, Refuse]) -> None:
    """After the worker's last try failed (storage or database down) or the check ran out of time: rejected
    with `upload_failed`, so the phone or admin stops waiting and asks again; `refusals` has the purposes
    that do more than mark the row (an empty media slot shows `failed`). Its staging file expires with the
    bucket's lifecycle rule."""
    row = await repo.upload_for_worker(session, upload_id, lock=True)
    if row is not None and row.status == "pending":
        await refusals.get(row.purpose, reject)(session, row, ErrorCode.UPLOAD_FAILED)
        await session.commit()


async def remove_files(storage: Storage, *keys: str) -> None:
    """Best effort, after the commit: a staging file left behind expires with the bucket's lifecycle rule
    (`staging/`, 1 day); an old avatar left behind is only unused space."""
    try:
        await storage.delete(*keys)
    except Exception as exc:  # the upload's outcome is already saved
        log.warning("upload_cleanup_failed", error_type=type(exc).__name__, storage_error=error_code(exc))


def stored_keys(row: MediaUpload) -> list[str]:
    """Where a photo (with its thumbnail) or an avatar is stored."""
    if row.purpose == "progress_photo":
        return [*photo_keys(row.user_id, row.client_uuid or row.id)]  # `or`: an upload without the phone's id
    return [f"users/{row.user_id}/avatar/{row.id}.webp"]


async def keep_image(
    session: AsyncSession, storage: Storage, row: MediaUpload, image: CleanImage
) -> list[str]:
    """Returns the replaced avatar's key, to delete after the commit."""
    keys = stored_keys(row)
    await storage.write(keys[0], image.data, STORED_TYPE)
    if row.purpose == "profile_photo":
        old = await users.set_avatar(session, row.user_id, keys[0])
        return [old] if old else []
    await storage.write(keys[1], cast(bytes, image.thumb), STORED_TYPE)  # photos always get one
    await repo.add_photo(
        session,
        id=row.id,
        user_id=row.user_id,
        client_uuid=row.client_uuid or row.id,
        taken_on=date.fromisoformat(row.target_ref["taken_on"]),
        object_key=keys[0],
        thumb_object_key=keys[1],
        width_px=image.width,
        height_px=image.height,
        size_bytes=len(image.data),
    )
    return []
