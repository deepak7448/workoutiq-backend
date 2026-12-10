"""The person's own data deletions (API.md §16). Phase 3: C4 only."""

from fastapi import APIRouter, Depends, Response

from app.api.deps import CurrentUser, RedisDep, WorkoutsServiceDep, current_user, sync_limit
from app.api.idempotency import forget_all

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
