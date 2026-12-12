"""Reports from the app (API.md §18)."""

import uuid

from fastapi import APIRouter

from app.api.deps import AdminPeopleServiceDep, CurrentUser, IdempotencyKey, RedisDep
from app.api.idempotency import claim_key, keep_key, release_key
from app.schemas.reports import NewReport, ReportReceipt

router = APIRouter(prefix="/api/v1/reports", tags=["reports"])


@router.post("", status_code=201)
async def create_report(
    body: NewReport,
    idempotency_key: IdempotencyKey,
    caller: CurrentUser,
    people: AdminPeopleServiceDep,
    redis: RedisDep,
) -> ReportReceipt:
    """A content error names an exercise, food or program; a coach answer one of the caller's coach
    answers; a bug neither (422 on the field). The same key and body again answer the first report's id.
    20 saved reports a day per person (429); replays and refused reports don't count."""
    report_id = uuid.uuid4()
    body_json = body.model_dump_json()
    first = await claim_key(redis, caller.user.id, "reports", idempotency_key, body_json, str(report_id))
    if first is not None:
        return ReportReceipt(id=uuid.UUID(first))
    try:
        await people.create_report(caller.user.id, body, report_id, redis)
    except Exception:
        await release_key(redis, caller.user.id, "reports", idempotency_key)
        raise
    await keep_key(redis, caller.user.id, "reports", idempotency_key)
    return ReportReceipt(id=report_id)
