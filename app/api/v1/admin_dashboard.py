"""The admin's shared lookups, Dashboard and Audit screens (API.md §19)."""

from fastapi import APIRouter, Request

from app.api.deps import AdminOverviewServiceDep, AdminPage, CurrentUser, admin_access
from app.core.pagination import AdminKeysetPage
from app.core.permissions import can
from app.schemas.admin import AuditRow, DashboardData, Lookups

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])


@router.get("/lookups", dependencies=admin_access("dashboard", "view"))
async def lookups(overview: AdminOverviewServiceDep) -> Lookups:
    """Equipment, groups, categories, featured slots, upload limits and staff names for every screen."""
    return await overview.lookups()


@router.get("/dashboard", dependencies=admin_access("dashboard", "view"))
async def dashboard(
    overview: AdminOverviewServiceDep, caller: CurrentUser, request: Request
) -> DashboardData:
    """Real counts (India time): users, active this week, Premium, workouts; 14 days of workouts and of the
    people who saved one; the last 6 audit entries for a caller with `audit.view` (else none)."""
    return await overview.dashboard(show_recent=can(request.app.state.rbac, caller.role, "audit", "view"))


@router.get("/audit", dependencies=admin_access("audit", "view"))
async def audit_log(overview: AdminOverviewServiceDep, page: AdminPage) -> AdminKeysetPage[AuditRow]:
    """Newest first. Entries are never changed or deleted."""
    return await overview.audit(page)
