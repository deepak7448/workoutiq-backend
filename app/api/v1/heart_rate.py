"""Heart-rate summaries (API.md §4.1 C6, C7, C11; §8). Like every sync write, these answer only 2xx, 401, 403,
413, 422, 429 and 5xx, which the phone's SyncApi maps to its outcomes."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Response

from app.api.deps import CurrentUser, HeartRateServiceDep, current_user, rate_limit, sync_limit
from app.core.pagination import KeysetPage, KeysetParams
from app.schemas.imports import MAX_HEART_RATE_REF, HeartRateKind, HeartRateUpload
from app.schemas.workouts import HeartRateSummary

router = APIRouter(prefix="/api/v1", tags=["heart-rate"], dependencies=[Depends(current_user)])
# ARCHITECTURE §9: other reads 300 / min. C6 also counts toward the daily health cap, in the service, once
# the upload is valid and the switch is on (rate_limit.count_health_upload).
read_limit = Depends(rate_limit("heart_rate", 300, 60))
HeartRateRef = Annotated[str, Path(alias="id", max_length=MAX_HEART_RATE_REF)]


@router.put("/heart-rate/{kind}/{id}", status_code=200, dependencies=[sync_limit])
async def upload_heart_rate(
    kind: HeartRateKind,
    ref: HeartRateRef,
    body: HeartRateUpload,
    caller: CurrentUser,
    heart_rate: HeartRateServiceDep,
) -> HeartRateSummary:
    """C6: `id` is the workout's client_uuid (kind `workout`) or `{platform}:{record id}` (`imported`).
    422 `hr_sync_off` while the person's switch is off."""
    return await heart_rate.upload(caller.user.id, kind, ref, body)


@router.delete("/heart-rate/{kind}/{id}", status_code=204, dependencies=[sync_limit])
async def delete_one_heart_rate(
    kind: HeartRateKind, ref: HeartRateRef, caller: CurrentUser, heart_rate: HeartRateServiceDep
) -> Response:
    """C11: one summary, by C6's path. 204 also when it is already gone, and while the switch is off."""
    await heart_rate.delete_one(caller.user.id, kind, ref)
    return Response(status_code=204)


@router.get("/me/heart-rate", status_code=200, dependencies=[read_limit])
async def list_heart_rate(
    caller: CurrentUser, heart_rate: HeartRateServiceDep, page: Annotated[KeysetParams, Depends()]
) -> KeysetPage[HeartRateSummary]:
    """Newest first."""
    return await heart_rate.list(caller.user.id, page)


@router.delete("/me/heart-rate", status_code=204, dependencies=[sync_limit])
async def delete_heart_rate(caller: CurrentUser, heart_rate: HeartRateServiceDep) -> Response:
    """C7: every summary, the workouts' and the imports'. 204 also when there were none."""
    await heart_rate.delete_all(caller.user.id)
    return Response(status_code=204)
