import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, joinedload

from app.models.auth import Profile, User, UserConsent, UserGoals, UserRole, UserSettings


async def get_by_email(session: AsyncSession, email: str) -> User | None:
    return await session.scalar(select(User).where(User.email == email))


async def get_by_id(session: AsyncSession, user_id: uuid.UUID) -> User | None:
    return await session.get(User, user_id)


async def get_with_profile(session: AsyncSession, user_id: uuid.UUID) -> User | None:
    """The user with role, profile (and its active program), settings and goals in one query (everything `Me`
    shows)."""
    query = (
        select(User)
        .where(User.id == user_id)
        .options(
            joinedload(User.profile).joinedload(Profile.active_plan),
            joinedload(User.settings),
            joinedload(User.goals),
        )
        .execution_options(populate_existing=True)
    )
    return await session.scalar(query)


async def create(session: AsyncSession, email: str) -> User:
    """Only the row: an unverified sign-up holds nothing else (ARCHITECTURE §6.1)."""
    user = User(email=email, staff_role=None)  # set, so reading it needs no query
    session.add(user)
    await session.flush()
    return user


def is_unfinished_sign_up(user: User) -> bool:
    """Only an address someone typed: it holds nothing and nobody can sign in to it."""
    return user.email_verified_at is None and user.password_hash is None and user.status == "active"


async def change_email(session: AsyncSession, user: User, email: str, now: datetime) -> bool:
    """False when another account has the address. An unfinished sign-up with it gives way: the caller has
    shown the person reads that inbox."""
    other = await get_by_email(session, email)
    if other is not None and not is_unfinished_sign_up(other):
        return False
    try:
        async with session.begin_nested():
            if other is not None:
                await session.execute(
                    delete(User).where(User.id == other.id, User.email_verified_at.is_(None))
                )
            await session.execute(
                update(User)
                .where(User.id == user.id)
                .values(email=email, email_verified_at=now, updated_at=func.now())
            )
    except IntegrityError:
        return False  # someone else finished signing up with it meanwhile
    return True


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


async def withdraw_consent(session: AsyncSession, user_id: uuid.UUID, kind: str, at: datetime) -> None:
    """Marks the person's open consents of `kind` withdrawn; the rows stay as the record."""
    await session.execute(
        update(UserConsent)
        .where(UserConsent.user_id == user_id, UserConsent.kind == kind, UserConsent.withdrawn_at.is_(None))
        .values(withdrawn_at=at, updated_at=func.now())
    )


async def list_consents(session: AsyncSession, user_id: uuid.UUID) -> list[UserConsent]:
    query = select(UserConsent).where(UserConsent.user_id == user_id).order_by(UserConsent.accepted_at.desc())
    return list(await session.scalars(query))


async def lock_settings(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Locks the settings row until commit, so two switch changes run one after the other."""
    query = select(UserSettings.user_id).where(UserSettings.user_id == user_id).with_for_update()
    await session.execute(query)


async def switch_is_on(
    session: AsyncSession, user_id: uuid.UUID, switch: InstrumentedAttribute[bool]
) -> bool:
    """A "Save … to your account" switch, read under a share lock kept until commit. Turning a switch off
    updates this row, so it waits for an upload in flight (and then deletes that one too), and an upload waits
    for a switch change in flight (and then sees it): nothing is ever left behind after a switch went off."""
    query = select(switch).where(UserSettings.user_id == user_id).with_for_update(read=True)
    return bool(await session.scalar(query))


async def save_goals(session: AsyncSession, user_id: uuid.UUID, values: dict[str, Any]) -> None:
    new = insert(UserGoals).values(user_id=user_id, **values)
    await session.execute(
        new.on_conflict_do_update(index_elements=["user_id"], set_={**values, "updated_at": func.now()})
    )


async def set_avatar(session: AsyncSession, user_id: uuid.UUID, object_key: str | None) -> str | None:
    """Returns the key it replaced, whose object the caller deletes."""
    old = await session.scalar(
        select(Profile.avatar_object_key).where(Profile.user_id == user_id).with_for_update()
    )
    await session.execute(
        update(Profile)
        .where(Profile.user_id == user_id)
        .values(avatar_object_key=object_key, updated_at=func.now())
    )
    return old


async def set_active_plan(session: AsyncSession, user_id: uuid.UUID, plan_id: uuid.UUID | None) -> None:
    await session.execute(
        update(Profile)
        .where(Profile.user_id == user_id)
        .values(active_plan_id=plan_id, updated_at=func.now())
    )


async def active_staff_role(session: AsyncSession, user_id: uuid.UUID) -> str | None:
    """The person's staff role; None for an app user, someone no longer staff, or a suspended or deleted
    account."""
    query = (
        select(UserRole.role)
        .join(User, User.id == UserRole.user_id)
        .where(UserRole.user_id == user_id, User.status == "active")
    )
    return await session.scalar(query)
