import uuid
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.models.auth import Profile, User, UserConsent, UserRole, UserSettings


async def get_by_email(session: AsyncSession, email: str) -> User | None:
    return await session.scalar(select(User).where(User.email == email))


async def get_by_id(session: AsyncSession, user_id: uuid.UUID) -> User | None:
    return await session.get(User, user_id)


async def get_with_profile(session: AsyncSession, user_id: uuid.UUID) -> User | None:
    """The user with role, profile and settings in one query (everything `Me` shows)."""
    query = (
        select(User)
        .where(User.id == user_id)
        .options(joinedload(User.profile), joinedload(User.settings))
        .execution_options(populate_existing=True)
    )
    return await session.scalar(query)


async def create(session: AsyncSession, email: str) -> User:
    """Only the row: an unverified sign-up holds nothing else (ARCHITECTURE §6.1)."""
    user = User(email=email)
    session.add(user)
    await session.flush()
    return user


async def add_profile(
    session: AsyncSession, user_id: uuid.UUID, full_name: str | None, date_of_birth: date | None
) -> None:
    """Every verified user has a profile and a settings row, so reads never handle a missing one."""
    session.add_all(
        [
            Profile(user_id=user_id, full_name=full_name, date_of_birth=date_of_birth),
            UserSettings(user_id=user_id),
        ]
    )


async def add_role(session: AsyncSession, user_id: uuid.UUID, role: str) -> None:
    session.add(UserRole(user_id=user_id, role=role))


async def add_consent(
    session: AsyncSession, user_id: uuid.UUID, kind: str, version: str, accepted_at: datetime
) -> UserConsent:
    consent = UserConsent(user_id=user_id, kind=kind, version=version, accepted_at=accepted_at)
    session.add(consent)
    await session.flush()
    return consent


async def list_consents(session: AsyncSession, user_id: uuid.UUID) -> list[UserConsent]:
    query = select(UserConsent).where(UserConsent.user_id == user_id).order_by(UserConsent.accepted_at.desc())
    return list(await session.scalars(query))
