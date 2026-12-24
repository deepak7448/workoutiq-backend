"""The nightly `purge_expired` (ARCHITECTURE §10, DATA_MODEL §16, DECISIONS D-9 decided 2026-12-12).

Account purges that didn't finish (a lost job, storage down) run first: they are the legal duty. Then each
sweep removes bounded batches, one commit each, so no lock or transaction grows with the backlog; a sweep
stops at its first short batch. Every account and every sweep is isolated: one that fails is logged (its
error type only), rolled back and tried again the next night, and the rest still run. Once all have run,
`PurgeFailed` names what failed, so the job is marked failed. Periods come from the `retention` setting.
Inactive accounts are never deleted (D-9)."""

import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

import structlog
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.storage import DeleteFailed, Storage
from app.repositories import nutrition, own_exercises
from app.repositories import privacy as repo
from app.services.account_deletion import purge_account
from app.services.admin.media import REFUSALS
from app.services.export import LOST_EXPORT_HOURS
from app.services.meta import MetaService
from app.services.uploads import give_up

log = structlog.get_logger()

# Rows per statement: each one a short transaction, whatever the backlog.
PURGE_BATCH = 1000
# A purge is queued when the account closes; the sweep only takes ones that job should long have finished.
PURGE_RETRY_AFTER = timedelta(hours=1)
PURGES_PER_RUN = 100
# A workout's heart-rate summary can reach the server before the workout; one whose workout hasn't come in
# this long never will (accepted 2026-12-10, security review L2).
ORPHAN_HEART_RATE_DAYS = 30
# Nights the orphan sweep looks back past its 30 days, so a week of missed nightly purges still catches up.
ORPHAN_HEART_RATE_WINDOW_DAYS = 7
# A check still pending after this never finishes (a lost job): a video check, the longest, ends within about
# 20 min with its 3 tries. The sweep rejects it with `upload_failed`, so the admin shows "upload again" and an
# empty media slot `failed` instead of waiting for good (admin sign-in review R3).
STUCK_UPLOAD_HOURS = 1

Batch = Callable[[int], Awaitable[Sequence[Any]]]
FileRows = list[tuple[uuid.UUID, str | None]]
FileBatch = Callable[[int], Awaitable[FileRows]]
Remove = Callable[[list[uuid.UUID]], Awaitable[None]]
Sweep = Callable[[], Awaitable[int]]


class PurgeFailed(Exception):
    """Raised in place of the real error: arq logs a failed job's exception, whose message could hold a
    database row's values. Carries only error types or the names of the sweeps that failed."""


async def sweep(session: AsyncSession, batch: Batch) -> int:
    """Runs `batch(PURGE_BATCH)` until it removes fewer."""
    total = 0
    while True:
        removed = await batch(PURGE_BATCH)
        await session.commit()
        total += len(removed)
        if len(removed) < PURGE_BATCH:
            return total


async def delete_files(storage: Storage, found: FileRows) -> list[uuid.UUID]:
    """The ids of the rows whose files are gone. When storage refuses some of a batch, each file is tried
    alone, so one refused file doesn't hold back the rest."""
    try:
        await storage.delete(*(key for _, key in found if key))
        return [row_id for row_id, _ in found]
    except DeleteFailed:
        pass
    gone = []
    for row_id, key in found:
        try:
            if key:
                await storage.delete(key)
        except DeleteFailed:
            continue
        gone.append(row_id)
    return gone


async def sweep_files(session: AsyncSession, storage: Storage, find: FileBatch, remove: Remove) -> int:
    """Like `sweep` for rows that point at a file: the files go first, then the rows, so a storage failure
    leaves the rows for the next night instead of files nothing points at. Files storage refused keep their
    rows and fail the sweep once the rest are done."""
    total, refused = 0, set()
    while True:
        found = await find(PURGE_BATCH)
        await session.commit()  # no transaction open while storage is called
        gone = await delete_files(storage, found)
        await remove(gone)
        await session.commit()
        total += len(gone)
        refused |= {row_id for row_id, _ in found} - set(gone)
        # A batch of only refused files would be found again and again.
        if len(found) < PURGE_BATCH or not gone:
            break
    if refused:
        raise DeleteFailed(len(refused))
    return total


async def purge_expired(
    session: AsyncSession, storage: Storage, redis: Redis, meta: MetaService
) -> dict[str, int]:
    """Returns how many of each went, for the log (counts only). Raises PurgeFailed after the last sweep if
    any account or sweep failed."""
    purged, unpurged = await retry_purges(session, storage, redis)
    removed = {"accounts": purged}
    failed = ["accounts"] if unpurged else []
    keep = await meta.retention()

    def rows(batch: Callable[..., Awaitable[Sequence[Any]]], *args: Any) -> Sweep:
        return partial(sweep, session, partial(batch, session, *args))

    def files(
        find: Callable[..., Awaitable[FileRows]], remove: Callable[..., Awaitable[None]], *args: Any
    ) -> Sweep:
        return partial(sweep_files, session, storage, partial(find, session, *args), partial(remove, session))

    # Lost export jobs, then expired export files, then old export rows (never a `ready` one).
    sweeps = [
        ("refresh_tokens", rows(repo.expired_tokens, keep.refresh_token_days)),
        ("email_codes", rows(repo.expired_codes, keep.email_code_days)),
        ("stuck_exports", rows(repo.fail_stuck_exports, LOST_EXPORT_HOURS)),
        ("export_files", files(repo.expired_export_files, repo.mark_exports_expired)),
        ("exports", rows(repo.old_exports, keep.export_row_days)),
        ("stuck_uploads", rows(give_up_stuck_uploads, STUCK_UPLOAD_HOURS)),
        ("uploads", files(repo.old_uploads, repo.delete_uploads, keep.staging_upload_hours)),
        ("audit_logs", rows(repo.old_audit_rows, keep.audit_log_months)),
        ("store_events", rows(repo.old_store_events, keep.store_events_months)),
        (
            "orphan_heart_rates",
            rows(repo.orphan_workout_heart_rates, ORPHAN_HEART_RATE_DAYS, ORPHAN_HEART_RATE_WINDOW_DAYS),
        ),
        # Own items the person deleted, kept only while a log still named them.
        ("unused_own_foods", rows(nutrition.unused_deleted_foods)),
        ("unused_own_exercises", rows(own_exercises.unused_deleted)),
    ]
    for name, run in sweeps:
        try:
            removed[name] = await run()
        except Exception as exc:
            await session.rollback()
            log.error("purge_sweep_failed", sweep=name, error_type=type(exc).__name__)
            failed.append(name)
    if failed:
        log.error("purge_expired_incomplete", failed=failed, unpurged_accounts=unpurged, **removed)
        raise PurgeFailed(", ".join(failed))
    return removed


async def give_up_stuck_uploads(session: AsyncSession, hours: int, limit: int) -> list[uuid.UUID]:
    """Each one as the worker gives up on a check (locked, still pending, its own commit)."""
    upload_ids = await repo.stuck_uploads(session, hours, limit)
    for upload_id in upload_ids:
        await give_up(session, upload_id, REFUSALS)
    return upload_ids


async def retry_purges(
    session: AsyncSession, storage: Storage, redis: Redis, retry_after: timedelta = PURGE_RETRY_AFTER
) -> tuple[int, int]:
    """Returns how many accounts were purged and how many failed (each waits for the next night). Taking an
    account counts an attempt, so one that keeps failing goes behind newer ones. After a restore, every
    listed account is taken at once (`retry_after` 0, scripts/after_restore.py)."""
    requested_before = datetime.now(UTC) - retry_after
    user_ids = await repo.take_unpurged(session, requested_before, PURGES_PER_RUN)
    await session.commit()
    purged = 0
    for user_id in user_ids:
        try:
            await purge_account(session, storage, redis, user_id)
        except Exception as exc:
            await session.rollback()
            log.error("account_purge_failed", error_type=type(exc).__name__)
            continue
        purged += 1
    return purged, len(user_ids) - purged
