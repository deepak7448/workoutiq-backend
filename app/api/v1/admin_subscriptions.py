"""The admin's Subscriptions screen, read only (API.md §19 `subscriptions.get`)."""

from fastapi import APIRouter

from app.api.deps import AdminOverviewServiceDep, Page, admin_access
from app.schemas.admin import SubscriptionsData

router = APIRouter(prefix="/api/v1/admin/subscriptions", tags=["admin"])


@router.get("", dependencies=admin_access("subscriptions", "view"))
async def subscriptions(overview: AdminOverviewServiceDep, page: Page) -> SubscriptionsData:
    """The stores' truth: every subscription with its status; store test purchases are marked `sandbox`.
    No prices (the stores show them)."""
    return await overview.subscriptions(page)
