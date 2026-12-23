"""The one refresh-token row per user (ARCHITECTURE §6.2)."""

import uuid
from datetime import datetime, timedelta

from sqlalchemy import case, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import RefreshToken, User


async def lock(session: AsyncSession, user_id: uuid.UUID) -> RefreshToken | None:
    """Locks the user's row in `users` and returns their token row, locked too, until the commit.

    The `users` lock makes sign-ins of one person run one after the other even when there is no token row
    yet, or only a revoked one: the second always sees, and replaces, the first. The token-row lock makes a
    sign-out or refresh sent meanwhile wait, then find its family gone."""
    await session.execute(select(User.id).where(User.id == user_id).with_for_update(key_share=True))
    return await session.scalar(select(RefreshToken).where(RefreshToken.user_id == user_id).with_for_update())


async def start(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    family_id: uuid.UUID,
    client: str,
    token_hash: bytes,
    expires_at: datetime,
    now: datetime,
) -> None:
    """A new sign-in replaces the user's row, whatever the client. Call `lock` first."""
    values = {
        "family_id": family_id,
        "client": client,
        "token_hash": token_hash,
        "rotated_at": None,
        "expires_at": expires_at,
        "revoked_at": None,
        "created_at": now,
        "last_used_at": now,
    }
    await session.execute(
        insert(RefreshToken)
        .values(user_id=user_id, **values)
        .on_conflict_do_update(index_elements=["user_id"], set_=values)
    )


async def rotate(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    family_id: uuid.UUID,
    presented: bytes,
    next_hash: bytes,
    now: datetime,
    grace: timedelta,
    admin_used_since: datetime,
) -> RefreshToken | None:
    """One atomic UPDATE. Accepts the live token (and rotates it to `next_hash`), or, within `grace` of the
    last rotation, the token that rotation replaced: its successor is `next_hash`, which the row already holds
    (two refreshes sent at once). `rotated_at` only moves on a real rotation, so retries can't stretch the
    window. An admin sign-in must also have been used (signed in or refreshed) at or after `admin_used_since`.
    None when the token isn't accepted."""
    rotating = RefreshToken.token_hash == presented
    just_replaced = (RefreshToken.token_hash == next_hash) & (RefreshToken.rotated_at > now - grace)
    statement = (
        update(RefreshToken)
        .where(
            RefreshToken.user_id == user_id,
            RefreshToken.family_id == family_id,
            RefreshToken.revoked_at.is_(None),
            RefreshToken.expires_at > now,
            or_(RefreshToken.client != "admin", RefreshToken.last_used_at >= admin_used_since),
            or_(rotating, just_replaced),
        )
        .values(
            token_hash=next_hash,
            rotated_at=case((rotating, now), else_=RefreshToken.rotated_at),
            last_used_at=now,
        )
        .returning(RefreshToken)
    )
    return await session.scalar(statement)


async def get(session: AsyncSession, user_id: uuid.UUID) -> RefreshToken | None:
    return await session.scalar(select(RefreshToken).where(RefreshToken.user_id == user_id))


async def revoke(
    session: AsyncSession, user_id: uuid.UUID, now: datetime, family_id: uuid.UUID | None = None
) -> uuid.UUID | None:
    """Ends the user's sign-in (only if it is `family_id`, when given). Returns the family that ended."""
    query = update(RefreshToken).where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
    if family_id is not None:
        query = query.where(RefreshToken.family_id == family_id)
    return await session.scalar(query.values(revoked_at=now).returning(RefreshToken.family_id))
