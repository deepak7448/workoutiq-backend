"""The admin's shared lookups, Dashboard and Audit screens (API.md §19)."""

from typing import Annotated

from fastapi import APIRouter, Query, Request

from app.api.deps import AdminOverviewServiceDep, CurrentUser, admin_access
from app.core.pagination import AdminPage
from app.core.permissions import can
from app.schemas.admin import AuditList, AuditRow, DashboardData, DashboardDays, Lookups

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])


@router.get("/lookups", dependencies=admin_access("dashboard", "view"))
async def lookups(overview: AdminOverviewServiceDep) -> Lookups:
    """Equipment, groups, categories, featured slots, upload limits and staff names for every screen."""
    return await overview.lookups()


@router.get("/dashboard", dependencies=admin_access("dashboard", "view"))
async def dashboard(
    overview: AdminOverviewServiceDep, caller: CurrentUser, request: Request, days: DashboardDays = 14
) -> DashboardData:
    """Real counts over the last `days` India days: users, exercises and programs with their growth, what
    needs attention, workouts and the people who saved one per day, content totals, and the last 6 audit
    entries for a caller with `audit.view` (else none)."""
    show_recent = can(request.app.state.rbac, caller.role, "audit", "view")
    return await overview.dashboard(days, show_recent)


@router.get("/audit", dependencies=admin_access("audit", "view"))
async def audit_log(
    overview: AdminOverviewServiceDep, query: Annotated[AuditList, Query()]
) -> AdminPage[AuditRow]:
    """Newest first unless sorted. Entries are never changed or deleted."""
    return await overview.audit(query)
