"""The recovery estimate (API.md §12; spec §19: labelled as an estimate)."""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends

from app.api.deps import CurrentUser, RecoveryServiceDep, current_user, personal_reads
from app.schemas.progress import Recovery

router = APIRouter(prefix="/api/v1", tags=["progress"], dependencies=[Depends(current_user), personal_reads])


@router.get("/recovery")
async def recovery(caller: CurrentUser, recovery: RecoveryServiceDep) -> Recovery:
    """Per muscle, from the person's synced workouts, as of now."""
    return await recovery.recovery(caller.user.id, datetime.now(UTC))
