"""Importing this package registers every table on `Base.metadata` (Alembic reads it)."""

from app.models import (
    activity,
    admin,
    auth,
    billing,
    body,
    catalogue,
    coach,
    configuration,
    imports,
    notifications,
    nutrition,
    privacy,
    programs,
    workouts,
)

__all__ = [
    "activity",
    "admin",
    "auth",
    "billing",
    "body",
    "catalogue",
    "coach",
    "configuration",
    "imports",
    "notifications",
    "nutrition",
    "privacy",
    "programs",
    "workouts",
]
