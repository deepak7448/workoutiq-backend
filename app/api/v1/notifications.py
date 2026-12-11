"""Notification preferences (API.md §14). The phone schedules every notification itself (DECISIONS D-3 = A),
so there are no push devices or server-sent notifications."""

from fastapi import APIRouter, Depends

from app.api.deps import CurrentUser, NotificationsServiceDep, current_user, personal_reads, sync_limit
from app.schemas.notifications import NotificationPrefs, SavedNotificationPrefs

router = APIRouter(
    prefix="/api/v1/notifications", tags=["notifications"], dependencies=[Depends(current_user)]
)


@router.get("/preferences", status_code=200, dependencies=[personal_reads])
async def get_preferences(
    caller: CurrentUser, notifications: NotificationsServiceDep
) -> SavedNotificationPrefs:
    """The saved preferences, or before the first PUT the new-user defaults (`enabled: false`) with
    `saved: false`."""
    return await notifications.preferences(caller.user.id)


@router.put("/preferences", status_code=200, dependencies=[sync_limit])
async def put_preferences(
    body: NotificationPrefs, caller: CurrentUser, notifications: NotificationsServiceDep
) -> SavedNotificationPrefs:
    """Replaces the whole document. The path is the identity, so a repeat is harmless (no
    `Idempotency-Key`)."""
    return await notifications.save(caller.user.id, body)
