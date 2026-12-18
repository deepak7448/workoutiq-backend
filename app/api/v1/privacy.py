"""The person's own data: export, account deletion and the scoped deletions (API.md §16)."""

import uuid

from fastapi import APIRouter, Depends, Response

from app.api.deps import (
    AccountDeletionServiceDep,
    ClientIp,
    CoachServiceDep,
    CurrentUser,
    ExportServiceDep,
    IdempotencyKey,
    RedisDep,
    WorkoutsServiceDep,
    current_user,
    rate_limit,
    sync_limit,
)
from app.api.idempotency import claim_key, forget_all, keep_key, release_key
from app.schemas.privacy import AccountDeletion, AccountDeletionRequest, DataExport

router = APIRouter(
    prefix="/api/v1/me",
    tags=["privacy"],
    dependencies=[Depends(current_user), sync_limit],
)


@router.delete("/auto-reps", status_code=204)
async def delete_auto_reps(caller: CurrentUser, workouts: WorkoutsServiceDep, redis: RedisDep) -> Response:
    """C4: every set's automatic count; kg, reps, method, confidence and corrected stay. Cheap and idempotent,
    so never replayed."""
    await workouts.clear_auto_reps(caller.user.id)
    # A remembered upload must not skip a later re-upload of the counts' workouts.
    await forget_all(redis, caller.user.id)
    return Response(status_code=204)


@router.delete("/coach-chats", status_code=204)
async def delete_coach_chats(caller: CurrentUser, coach: CoachServiceDep) -> None:
    """Every coach conversation and message of the caller (sync_privacy.json `coach_chats`). Idempotent."""
    await coach.delete_all(caller.user.id)


@router.post("/export", status_code=202)
async def request_export(
    idempotency_key: IdempotencyKey, caller: CurrentUser, exports: ExportServiceDep, redis: RedisDep
) -> DataExport:
    """Everything the server holds about the caller, as a zip built by the worker; poll
    `GET /v1/me/export/{id}`. One running export at a time (409 `export_running`), 3 a day (429). The same
    key again answers the first export."""
    # Read once: after a refused insert the session has rolled back and `caller.user` can't be read again.
    user_id, export_id = caller.user.id, uuid.uuid4()
    first = await claim_key(redis, user_id, "export", idempotency_key, "", str(export_id))
    if first is not None:
        return await exports.replay(user_id, uuid.UUID(first))
    try:
        started = await exports.request(user_id, export_id)
    except Exception:
        await release_key(redis, user_id, "export", idempotency_key)
        raise
    await keep_key(redis, user_id, "export", idempotency_key)
    return started


@router.get("/export", status_code=200)
async def latest_export(caller: CurrentUser, exports: ExportServiceDep) -> DataExport | None:
    """The caller's newest export, for a phone that doesn't know its id (a new log-in, another phone, a 409
    `export_running`); null when there is none."""
    return await exports.latest(caller.user.id)


@router.get("/export/{export_id}", status_code=200)
async def get_export(export_id: uuid.UUID, caller: CurrentUser, exports: ExportServiceDep) -> DataExport:
    """`ready`: `download_url` is a 5-minute link (ask again for a new one) until `expires_at`. Another
    person's export → 404."""
    return await exports.get(caller.user.id, export_id)


# After the router's current_user, so the limit is per person (like password change).
@router.delete("", status_code=202, dependencies=[Depends(rate_limit("account_delete", 5, 60))])
async def delete_account(
    body: AccountDeletionRequest, caller: CurrentUser, deletion: AccountDeletionServiceDep, ip: ClientIp
) -> AccountDeletion:
    """Closes the account now (every token stops working, sign-in fails), emails a notice and erases its data
    within minutes. No undo. Wrong password → 422 `password` (an account
    without one sends a fresh Google token instead); the last active admin → 409 `last_admin`."""
    return await deletion.delete_own(caller, body, ip)
