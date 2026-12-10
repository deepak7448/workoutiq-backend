import uuid
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import EmailCode


async def invalidate_unused(session: AsyncSession, user_id: uuid.UUID, purpose: str, now: datetime) -> None:
    await session.execute(
        update(EmailCode)
        .where(EmailCode.user_id == user_id, EmailCode.purpose == purpose, EmailCode.used_at.is_(None))
        .values(used_at=now)
    )


async def add(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    purpose: str,
    code_hmac: bytes,
    expires_at: datetime,
) -> None:
    session.add(EmailCode(user_id=user_id, purpose=purpose, code_hmac=code_hmac, expires_at=expires_at))


async def latest(session: AsyncSession, user_id: uuid.UUID, purpose: str) -> EmailCode | None:
    query = (
        select(EmailCode)
        .where(EmailCode.user_id == user_id, EmailCode.purpose == purpose)
        .order_by(EmailCode.created_at.desc())
        .limit(1)
    )
    return await session.scalar(query)


async def claim_attempt(
    session: AsyncSession, code_id: uuid.UUID, now: datetime, max_attempts: int
) -> int | None:
    """Counts one try *before* the code is compared, and only while the code is live with tries left; returns
    the new count, or None when refused. Row locking makes this the gate: of any number of parallel guesses,
    at most `max_attempts` get compared."""
    query = (
        update(EmailCode)
        .where(
            EmailCode.id == code_id,
            EmailCode.used_at.is_(None),
            EmailCode.expires_at > now,
            EmailCode.attempts < max_attempts,
        )
        .values(attempts=EmailCode.attempts + 1)
        .returning(EmailCode.attempts)
    )
    return await session.scalar(query)


async def use(session: AsyncSession, code_id: uuid.UUID, now: datetime) -> bool:
    """Marks the code used only if it is still unused and live, in one statement, so of two parallel requests
    with the right code exactly one succeeds (the second waits on the row lock, then matches nothing)."""
    query = (
        update(EmailCode)
        .where(EmailCode.id == code_id, EmailCode.used_at.is_(None), EmailCode.expires_at > now)
        .values(used_at=now)
        .returning(EmailCode.id)
    )
    return (await session.scalar(query)) is not None
