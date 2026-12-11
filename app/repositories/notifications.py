"""Notification preferences, always scoped to the owner (the user id is the primary key)."""

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.notifications import NotificationPreferences


async def get(session: AsyncSession, user_id: uuid.UUID) -> NotificationPreferences | None:
    return await session.scalar(
        select(NotificationPreferences).where(NotificationPreferences.user_id == user_id)
    )


async def save(session: AsyncSession, user_id: uuid.UUID, values: dict[str, Any]) -> None:
    """Replaces the person's row, or adds it: one statement, so two first saves can't collide."""
    await session.execute(
        insert(NotificationPreferences)
        .values(user_id=user_id, **values)
        .on_conflict_do_update(index_elements=["user_id"], set_={**values, "updated_at": func.now()})
    )
