"""The admin's Reports screen (API.md §19 `reports.*`)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import AdminPeopleServiceDep, CurrentUser, admin_access
from app.core.pagination import AdminPage
from app.schemas.admin import ReportList, ReportNote, ReportsSummary, ReportStatusChange, ReportView

router = APIRouter(prefix="/api/v1/admin/reports", tags=["admin"])


@router.get("", dependencies=admin_access("reports", "view"))
async def list_reports(
    people: AdminPeopleServiceDep, query: Annotated[ReportList, Query()]
) -> AdminPage[ReportView]:
    """Newest first unless sorted."""
    return await people.reports(query)


@router.get("/summary", dependencies=admin_access("reports", "view"))  # before `/{report_id}`
async def reports_summary(people: AdminPeopleServiceDep, caller: CurrentUser) -> ReportsSummary:
    """Open, not resolved and assigned to the caller, resolved in the last 7 days."""
    return await people.reports_summary(caller)


@router.get("/{report_id}", dependencies=admin_access("reports", "view"))
async def get_report(report_id: uuid.UUID, people: AdminPeopleServiceDep) -> ReportView:
    return await people.report(report_id)


@router.patch("/{report_id}/status", dependencies=admin_access("reports", "edit"))
async def set_status(
    report_id: uuid.UUID, body: ReportStatusChange, people: AdminPeopleServiceDep, caller: CurrentUser
) -> ReportView:
    """Resolving needs a note (422 `note`); `in_review` assigns the report to the caller if nobody has it."""
    return await people.set_report_status(caller, report_id, body.status, body.note)


@router.put("/{report_id}/note", dependencies=admin_access("reports", "edit"))
async def save_note(
    report_id: uuid.UUID, body: ReportNote, people: AdminPeopleServiceDep, caller: CurrentUser
) -> ReportView:
    return await people.save_report_note(caller, report_id, body.note)
