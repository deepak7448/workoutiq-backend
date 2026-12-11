"""Notification preferences (API.md §14). Stored only: the phone schedules and sends every notification
(DECISIONS D-3 = A)."""

import uuid
from datetime import time

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.notifications import NotificationPreferences
from app.repositories import notifications as repo
from app.schemas.notifications import NotificationPrefs, SavedNotificationPrefs


def prefs_of(row: NotificationPreferences) -> SavedNotificationPrefs:
    values = {name: getattr(row, name) for name in NotificationPrefs.model_fields}
    values["reminder_time"] = row.reminder_time.strftime("%H:%M")
    return SavedNotificationPrefs(**values, saved=True)


class NotificationsService:
    def __init__(self, session: AsyncSession, new_user: NotificationPrefs) -> None:
        self.session = session
        self.new_user = new_user

    async def preferences(self, user_id: uuid.UUID) -> SavedNotificationPrefs:
        """The saved preferences, else the new-user defaults (nothing is written by a read)."""
        row = await repo.get(self.session, user_id)
        if row is None:
            return SavedNotificationPrefs(**self.new_user.model_dump(), saved=False)
        return prefs_of(row)

    async def save(self, user_id: uuid.UUID, prefs: NotificationPrefs) -> SavedNotificationPrefs:
        values = prefs.model_dump() | {"reminder_time": time.fromisoformat(prefs.reminder_time)}
        await repo.save(self.session, user_id, values)
        await self.session.commit()
        return SavedNotificationPrefs(**prefs.model_dump(), saved=True)
