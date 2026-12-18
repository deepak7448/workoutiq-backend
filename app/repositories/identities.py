"""Google / Apple sign-in links (`auth_identities`)."""

import uuid

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import AuthIdentity, User


async def user_of(session: AsyncSession, provider: str, subject: str) -> User | None:
    query = (
        select(User)
        .join(AuthIdentity, AuthIdentity.user_id == User.id)
        .where(AuthIdentity.provider == provider, AuthIdentity.subject == subject)
    )
    return await session.scalar(query)


async def link(session: AsyncSession, user_id: uuid.UUID, provider: str, subject: str) -> None:
    """Two sign-ins at once may both link: the second changes nothing."""
    new = insert(AuthIdentity).values(user_id=user_id, provider=provider, subject=subject)
    await session.execute(new.on_conflict_do_nothing(index_elements=["provider", "subject"]))


async def unlink_all(session: AsyncSession, user_id: uuid.UUID) -> None:
    await session.execute(delete(AuthIdentity).where(AuthIdentity.user_id == user_id))


async def list_links(session: AsyncSession, user_id: uuid.UUID) -> list[AuthIdentity]:
    query = select(AuthIdentity).where(AuthIdentity.user_id == user_id).order_by(AuthIdentity.created_at)
    return list(await session.scalars(query))
