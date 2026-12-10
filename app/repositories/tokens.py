import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import RefreshToken


async def add(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    family_id: uuid.UUID,
    jti_hash: bytes,
    client: str,
    expires_at: datetime,
) -> None:
    token = RefreshToken(
        user_id=user_id, family_id=family_id, jti_hash=jti_hash, client=client, expires_at=expires_at
    )
    session.add(token)


async def use(session: AsyncSession, jti_hash: bytes, now: datetime, grace: timedelta) -> RefreshToken | None:
    """Marks a live token used and returns it, in one statement (the row lock orders parallel requests). A
    token first used less than `grace` ago still passes, keeping its first `used_at`, so the window can't be
    stretched. None if the token is unknown, revoked, expired, or used longer ago than that."""
    query = (
        update(RefreshToken)
        .where(
            RefreshToken.jti_hash == jti_hash,
            or_(RefreshToken.used_at.is_(None), RefreshToken.used_at > now - grace),
            RefreshToken.revoked_at.is_(None),
            RefreshToken.expires_at > now,
        )
        .values(used_at=func.coalesce(RefreshToken.used_at, now))
        .returning(RefreshToken)
    )
    return await session.scalar(query)


async def get(session: AsyncSession, jti_hash: bytes) -> RefreshToken | None:
    return await session.scalar(select(RefreshToken).where(RefreshToken.jti_hash == jti_hash))


async def revoke_family(session: AsyncSession, family_id: uuid.UUID, now: datetime) -> None:
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.family_id == family_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )


async def revoke_all(
    session: AsyncSession, user_id: uuid.UUID, now: datetime, *, keep_family: uuid.UUID | None = None
) -> set[uuid.UUID]:
    """Revokes the user's live tokens and returns their families (their access tokens get blocked too)."""
    query = update(RefreshToken).where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
    if keep_family is not None:
        query = query.where(RefreshToken.family_id != keep_family)
    families = await session.scalars(query.values(revoked_at=now).returning(RefreshToken.family_id))
    return set(families)
