"""Importing this package registers every table on `Base.metadata` (Alembic reads it)."""

from app.models import (
    activity,
    auth,
    billing,
    catalogue,
    configuration,
    imports,
    nutrition,
    programs,
    workouts,
)

__all__ = [
    "activity",
    "auth",
    "billing",
    "catalogue",
    "configuration",
    "imports",
    "nutrition",
    "programs",
    "workouts",
]
