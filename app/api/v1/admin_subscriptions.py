"""The admin's Subscriptions screen, read only (API.md §19 `subscriptions.get`)."""

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import AdminOverviewServiceDep, admin_access
from app.schemas.admin import SubscriberList, SubscriptionsData

router = APIRouter(prefix="/api/v1/admin/subscriptions", tags=["admin"])


@router.get("", dependencies=admin_access("subscriptions", "view"))
async def subscriptions(
    overview: AdminOverviewServiceDep, query: Annotated[SubscriberList, Query()]
) -> SubscriptionsData:
    """The stores' truth: every subscription with its status; store test purchases are marked `sandbox`.
    No prices (the stores show them)."""
    return await overview.subscriptions(query)
