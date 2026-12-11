"""Importing this package registers every table on `Base.metadata` (Alembic reads it)."""

from app.models import (
    activity,
    auth,
    billing,
    body,
    catalogue,
    coach,
    configuration,
    imports,
    notifications,
    nutrition,
    programs,
    workouts,
)

__all__ = [
    "activity",
    "auth",
    "billing",
    "body",
    "catalogue",
    "coach",
    "configuration",
    "imports",
    "notifications",
    "nutrition",
    "programs",
    "workouts",
]
