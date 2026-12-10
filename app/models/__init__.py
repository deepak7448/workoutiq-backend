"""Importing this package registers every table on `Base.metadata` (Alembic reads it)."""

from app.models import auth, billing, catalogue, nutrition, programs

__all__ = ["auth", "billing", "catalogue", "nutrition", "programs"]
