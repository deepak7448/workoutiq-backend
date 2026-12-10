import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal, cast

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.messages import ErrorCode
from app.core.permissions import Role, StaffRole
from app.core.security import hash_password
from app.models.auth import User
from app.repositories import users
from app.schemas.me import (
    Consent,
    ConsentCreate,
    ConsentList,
    Me,
    Profile,
    ProfileUpdate,
    Settings,
    SettingsUpdate,
    UserStatus,
)
from app.services import audit

Plan = Literal["free", "premium"]
# last_active_at feeds the admin's "last active" column; hourly is precise enough and saves a write
# on every request.
LAST_ACTIVE_EVERY = timedelta(hours=1)


def plan_of(user: User) -> Plan:
    # Subscriptions arrive in phase 8; until then everyone is on the free plan.
    return "free"


def role_of(user: User) -> Role:
    # The user_roles CHECK constraint keeps the value to the staff roles.
    return cast(Role, user.staff_role.role) if user.staff_role else "user"


class UsersService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def load(self, user_id: uuid.UUID) -> User:
        user = await users.get_with_profile(self.session, user_id)
        if user is None:  # deleted between authentication and now
            raise AppError(ErrorCode.UNAUTHENTICATED)
        return user

    async def me(self, user_id: uuid.UUID) -> Me:
        user = await self.load(user_id)
        return Me(
            id=user.id,
            email=user.email,
            email_verified=user.email_verified_at is not None,
            role=role_of(user),
            plan=plan_of(user),
            status=cast(UserStatus, user.status),
            profile=Profile.model_validate(user.profile),
            settings=Settings.model_validate(user.settings),
        )

    async def update_profile(self, user_id: uuid.UUID, changes: ProfileUpdate) -> Profile:
        user = await self.load(user_id)
        for field, value in changes.model_dump(exclude_unset=True).items():
            setattr(user.profile, field, value)
        await self.session.commit()
        return Profile.model_validate(user.profile)

    async def update_settings(self, user_id: uuid.UUID, changes: SettingsUpdate) -> Settings:
        user = await self.load(user_id)
        values = changes.model_dump(exclude_unset=True)
        if "hr_to_account" in values and values["hr_to_account"] != user.settings.hr_to_account:
            user.settings.hr_to_account_changed_at = datetime.now(UTC)
        for field, value in values.items():
            setattr(user.settings, field, value)
        await self.session.commit()
        return Settings.model_validate(user.settings)

    async def list_consents(self, user_id: uuid.UUID) -> ConsentList:
        rows = await users.list_consents(self.session, user_id)
        return ConsentList(items=[Consent.model_validate(row) for row in rows])

    async def add_consent(self, user_id: uuid.UUID, consent: ConsentCreate) -> Consent:
        row = await users.add_consent(self.session, user_id, consent.kind, consent.version, datetime.now(UTC))
        await self.session.commit()
        return Consent.model_validate(row)

    async def touch_active(self, user: User) -> None:
        now = datetime.now(UTC)
        if user.last_active_at and now - user.last_active_at < LAST_ACTIVE_EVERY:
            return
        user.last_active_at = now
        await self.session.commit()

    async def create_staff(self, email: str, password: str, role: StaffRole, full_name: str | None) -> User:
        """For scripts/create_staff.py: the first admin can't be made through the API."""
        if await users.get_by_email(self.session, email):
            raise AppError(ErrorCode.CONFLICT, details={"email": "taken"})
        user = await users.create(self.session, email)
        await users.add_profile(self.session, user.id, full_name, date_of_birth=None)
        user.password_hash = await hash_password(password)
        user.email_verified_at = datetime.now(UTC)
        await users.add_role(self.session, user.id, role)
        await audit.record(
            self.session,
            actor_user_id=None,
            actor_role="system",
            action="staff.create",
            target_type="user",
            target_id=str(user.id),
            details={"role": role},
        )
        await self.session.commit()
        return user
