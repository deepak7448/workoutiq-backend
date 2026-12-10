from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import AuditLog


async def add(session: AsyncSession, entry: AuditLog) -> None:
    session.add(entry)
