import uuid
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import AuditLog
from app.repositories import audit


async def record(
    session: AsyncSession,
    *,
    actor_user_id: uuid.UUID | None,
    actor_role: str,
    action: str,
    target_type: str,
    target_id: str,
    target_version: int | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Adds an audit row to the caller's transaction. `details` must never hold personal data."""
    request_id = structlog.contextvars.get_contextvars().get("request_id")
    entry = AuditLog(
        actor_user_id=actor_user_id,
        actor_role=actor_role,
        action=action,
        target_type=target_type,
        target_id=target_id,
        target_version=target_version,
        details=details or {},
        request_id=uuid.UUID(request_id) if request_id else None,
    )
    await audit.add(session, entry)
