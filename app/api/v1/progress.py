"""Progress summaries and personal records (API.md §11; progress.json). Estimates are labelled so."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.deps import CurrentUser, ProgressServiceDep, current_user, personal_reads
from app.core.instants import Today
from app.schemas.progress import PersonalRecord, Progress, ProgressRange

router = APIRouter(
    prefix="/api/v1/progress", tags=["progress"], dependencies=[Depends(current_user), personal_reads]
)


@router.get("")
async def progress(
    caller: CurrentUser,
    progress: ProgressServiceDep,
    span: Annotated[ProgressRange, Query(alias="range")] = "month",
    today: Annotated[Today | None, Query()] = None,
    strength: bool = False,
) -> Progress:
    """Weeks up to `today` (the person's local day, within a day of the server's UTC day; that UTC day if
    missing). The ranges in `plans.free_progress_ranges` (week, month) are free; the others and
    `strength=true` are Premium (DECISIONS D-19)."""
    return await progress.progress(caller.user, span, today, strength)


@router.get("/records")
async def records(caller: CurrentUser, progress: ProgressServiceDep) -> list[PersonalRecord]:
    """Current records, newest first."""
    return await progress.records(caller.user.id)
