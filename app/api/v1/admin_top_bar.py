"""The admin's top bar (API.md §19): search over the lists, and the notifications bell. Every staff role has
them; what they show follows the caller's permissions."""

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import AdminTopBarServiceDep, CurrentUser, admin_access
from app.schemas.admin import NotificationList, NotificationsPage, SearchHit, SearchQuery

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])


@router.get("/search", dependencies=admin_access("dashboard", "view"))
async def search(
    top_bar: AdminTopBarServiceDep, caller: CurrentUser, q: Annotated[SearchQuery, Query()]
) -> list[SearchHit]:
    """Up to 5 of each type the caller's role may list (users, exercises, programs, foods, muscles), each
    list's own `q`, by name."""
    return await top_bar.search(caller, q)


@router.get("/notifications", dependencies=admin_access("dashboard", "view"))
async def notifications(
    top_bar: AdminTopBarServiceDep, caller: CurrentUser, query: Annotated[NotificationList, Query()]
) -> NotificationsPage:
    """The last 30 days, newest first: new reports (roles that see reports) and the caller's checked videos;
    `unread` counts those since the caller last marked them seen."""
    return await top_bar.notifications(caller, query)


@router.post("/notifications/seen", status_code=204, dependencies=admin_access("dashboard", "view"))
async def mark_seen(top_bar: AdminTopBarServiceDep, caller: CurrentUser) -> None:
    await top_bar.mark_seen(caller)
