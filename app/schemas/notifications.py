from typing import Annotated, Any, Self

from pydantic import BaseModel, ConfigDict, Field

# The phone's reminder time: "HH:MM", 24-hour, its local time (notification_plan.dart parseHm).
ReminderTime = Annotated[str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]


class NotificationPrefs(BaseModel):
    """The whole document, as the phone stores it (SettingsService.notifications): the master switch, the
    reminder time and one switch per notifications.json type. PUT replaces all of it."""

    # Strict: JSON true/false only, never "true" or 1.
    model_config = ConfigDict(extra="forbid", strict=True)

    enabled: bool
    reminder_time: ReminderTime
    workout_reminders: bool
    scheduled_workouts: bool
    hydration_reminders: bool
    workout_completion: bool
    progress_reports: bool
    personal_records: bool

    @classmethod
    def new_user(cls, copy_profile: dict[str, Any]) -> Self:
        """copy_profile.json `settings_defaults.new_user.notifications`, with its types_when_enabled as the
        type switches (what the phone sets the first time notifications are turned on)."""
        defaults = copy_profile["settings_defaults"]["new_user"]["notifications"]
        return cls(
            enabled=defaults["enabled"],
            reminder_time=defaults["reminder_time"],
            **defaults["types_when_enabled"],
        )


class SavedNotificationPrefs(NotificationPrefs):
    # False: the person never saved any, so these are the new-user defaults (the phone keeps its own choices).
    saved: bool
