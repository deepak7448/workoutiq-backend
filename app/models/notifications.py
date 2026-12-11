"""Notification preferences (DATA_MODEL §12). The phone schedules every notification itself (DECISIONS
D-3 = A); the server only keeps the person's choices so they follow them to a new phone."""

import uuid
from datetime import time

from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, Timestamps
from app.models.auth import owner_fk


class NotificationPreferences(Timestamps, Base):
    """One row per person, written by the first PUT; until then GET answers the new-user defaults."""

    __tablename__ = "notification_preferences"

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk(), primary_key=True)
    enabled: Mapped[bool] = mapped_column(server_default="false")  # "Allow notifications" starts off
    reminder_time: Mapped[time]  # the phone's local time for workout_reminders
    # The six notifications.json types.
    workout_reminders: Mapped[bool]
    scheduled_workouts: Mapped[bool]
    hydration_reminders: Mapped[bool]
    workout_completion: Mapped[bool]
    progress_reports: Mapped[bool]
    personal_records: Mapped[bool]
