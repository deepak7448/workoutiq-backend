"""The admin's top bar (API.md §19): one search box over the lists, and the notifications bell.

Search uses each list's own `q` and shows only what those lists show, of the lists the caller's role may
view; finding a person is not opening their page, so it writes no `user.view` audit row. Notifications are
read from rows that already exist (new reports; the caller's checked video uploads); only when the caller
last looked is stored (`user_roles.notifications_seen_at`).
"""

from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import AdminListParams
from app.core.permissions import Matrix, can
from app.repositories import admin as people
from app.repositories import admin_content as content
from app.schemas import admin as out
from app.services.auth import Caller

HITS_PER_TYPE = 5
# The bell covers this many days back; older news has been dealt with on the lists.
NOTIFICATION_DAYS = 30

Search = Callable[[AsyncSession, str, int], Awaitable[Sequence[Row[Any, str, str | None]]]]
# Each type of hit, the list permission that shows it, and its query: (id, title, subtitle) rows.
SEARCHES: dict[str, tuple[str, Search]] = {
    "user": ("users", people.search_users),
    "exercise": ("exercises", content.search_exercises),
    "program": ("programs", content.search_programs),
    "food": ("nutrition", content.search_foods),
    "muscle": ("muscles", content.search_muscles),
}


class AdminTopBarService:
    def __init__(self, session: AsyncSession, rbac: Matrix) -> None:
        self.session = session
        self.rbac = rbac

    async def search(self, caller: Caller, q: str) -> list[out.SearchHit]:
        """Up to HITS_PER_TYPE of each type the caller may list, by name."""
        hits = []
        for kind, (area, find) in SEARCHES.items():
            if not can(self.rbac, caller.role, area, "view"):
                continue
            for row_id, title, subtitle in await find(self.session, q, HITS_PER_TYPE):
                hits.append(out.SearchHit(type=kind, id=str(row_id), title=title, subtitle=subtitle))
        return hits

    async def notifications(self, caller: Caller, params: AdminListParams) -> out.NotificationsPage:
        since = datetime.now(UTC) - timedelta(days=NOTIFICATION_DAYS)
        show_reports = can(self.rbac, caller.role, "reports", "view")
        found = people.notifications(caller.user.id, show_reports, since)
        seen_at = await people.notifications_seen_at(self.session, caller.user.id)
        page, unread = await people.notifications_page(self.session, found, seen_at, params)
        items = [
            out.AdminNotification(
                id=row.id,
                kind=row.kind,
                at=row.at,
                unread=seen_at is None or row.at > seen_at,
                target_id=row.target_id,
                name=row.name,
                detail=row.detail,
            )
            for row in page.items
        ]
        return out.NotificationsPage(
            items=items, next_cursor=page.next_cursor, total=page.total, unread=unread
        )

    async def mark_seen(self, caller: Caller) -> None:
        await people.mark_notifications_seen(self.session, caller.user.id)
        await self.session.commit()
