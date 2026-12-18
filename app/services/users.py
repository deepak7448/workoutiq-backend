import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Literal, cast

from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.storage import Storage
from app.core.errors import AppError, field_error
from app.core.messages import ErrorCode, FieldError
from app.core.permissions import Role, StaffRole
from app.core.security import hash_password
from app.models.auth import User
from app.repositories import activity, catalogue, heart_rate, subscriptions, uploads, users
from app.schemas.me import (
    ACTIVITY_NOTICE_VERSION,
    HEART_RATE_NOTICE_VERSION,
    ActiveProgram,
    Consent,
    ConsentCreate,
    ConsentList,
    Goals,
    Me,
    Profile,
    ProfileUpdate,
    Settings,
    SettingsUpdate,
    UserStatus,
)
from app.services import audit
from app.services.meta import MetaService

Plan = Literal["free", "premium"]
# Each "Save … to your account" switch: its consent kind, notice version, and what turning it off deletes
# (heart rate: C7; activity: everything but the goals, DECISIONS D-8).
SWITCHES: dict[str, tuple[str, str, Callable[[AsyncSession, uuid.UUID], Awaitable[None]]]] = {
    "hr_to_account": ("heart_rate", HEART_RATE_NOTICE_VERSION, heart_rate.delete_all),
    "activity_to_account": ("activity", ACTIVITY_NOTICE_VERSION, activity.delete_saved),
}
# last_active_at feeds the admin's "last active" column; hourly is precise enough and saves a write
# on every request.
LAST_ACTIVE_EVERY = timedelta(hours=1)


async def plan_of(meta: MetaService, user_id: uuid.UUID) -> Plan:
    """The one plan check: Premium only while a store-confirmed subscription gives access (DATA_MODEL §13).
    Read fresh on every check, so a refund or a renewal applies on the next request. `meta` brings the
    request's session and the sandbox rule (ConfigKey.SANDBOX_PURCHASE_ACCOUNTS)."""
    sandbox_counts = await meta.sandbox_purchases_count_for(user_id)
    return "premium" if await subscriptions.has_access(meta.session, user_id, sandbox_counts) else "free"


async def require_premium(meta: MetaService, user_id: uuid.UUID) -> None:
    if await plan_of(meta, user_id) != "premium":
        raise AppError(ErrorCode.PREMIUM_REQUIRED)


def role_of(user: User) -> Role:
    # The user_roles CHECK constraint keeps the value to the staff roles.
    return cast(Role, user.staff_role.role) if user.staff_role else "user"


# Presigned links to private photos live 5 minutes (ARCHITECTURE §11).
PHOTO_LINK_TTL_S = 300


class UsersService:
    def __init__(self, session: AsyncSession, storage: Storage, meta: MetaService) -> None:
        self.session = session
        self.storage = storage
        self.meta = meta

    async def load(self, user_id: uuid.UUID) -> User:
        user = await users.get_with_profile(self.session, user_id)
        if user is None:  # deleted between authentication and now
            raise AppError(ErrorCode.UNAUTHENTICATED)
        return user

    async def me(self, user_id: uuid.UUID) -> Me:
        return await self.me_of(await self.load(user_id))

    async def me_of(self, user: User) -> Me:
        return Me(
            id=user.id,
            email=user.email,
            email_verified=user.email_verified_at is not None,
            has_password=user.password_hash is not None,
            role=role_of(user),
            plan=await plan_of(self.meta, user.id),
            status=cast(UserStatus, user.status),
            profile=await self.profile_of(user),
            goals=Goals.model_validate(user.goals) if user.goals else None,
            settings=Settings.model_validate(user.settings),
            restored_at=user.restored_at,
        )

    async def profile_of(self, user: User) -> Profile:
        profile = Profile.model_validate(user.profile)
        if user.profile.active_plan:
            profile.active_program_id = user.profile.active_plan.key
        if user.profile.avatar_object_key:
            profile.avatar_url = await self.storage.presign_get(
                user.profile.avatar_object_key, "image/webp", PHOTO_LINK_TTL_S
            )
        return profile

    async def update_profile(self, user_id: uuid.UUID, changes: ProfileUpdate) -> Profile:
        user = await self.load(user_id)
        for field, value in changes.model_dump(exclude_unset=True).items():
            setattr(user.profile, field, value)
        await self.session.commit()
        return await self.profile_of(user)

    async def set_goals(self, user_id: uuid.UUID, goals: Goals) -> Goals:
        wanted = set(goals.equipment_ids)
        unknown = wanted - await catalogue.known_equipment(self.session, wanted)
        if unknown:
            index = next(i for i, key in enumerate(goals.equipment_ids) if key in unknown)
            raise field_error(f"equipment_ids[{index}]", FieldError.FIELD_INVALID)
        await users.save_goals(self.session, user_id, goals.model_dump())
        await self.session.commit()
        return goals

    async def set_active_program(self, user: User, choice: ActiveProgram) -> ActiveProgram:
        plan_id = None
        if choice.program_id is not None:
            found = await catalogue.program_id_and_access(self.session, choice.program_id)
            if found is None:
                raise field_error("program_id", FieldError.FIELD_INVALID)
            plan_id, access = found
            if access == "premium" and (await self.meta.plans()).limits_enabled:
                await require_premium(self.meta, user.id)
        await users.set_active_plan(self.session, user.id, plan_id)
        await self.session.commit()
        return choice

    async def delete_avatar(self, user_id: uuid.UUID) -> None:
        """Also an upload still running: deleted first, which waits for a worker that is setting the photo, so
        that none can set it afterwards. The lock keeps a new upload's file out of the folder until then."""
        await uploads.lock_photo(self.session, user_id, "avatar")
        staging_keys = await uploads.delete_avatar_uploads(self.session, user_id)
        await users.set_avatar(self.session, user_id, None)
        # The objects first: if that fails, nothing changed and the person can try again. The whole folder: a
        # failed upload may have left a file.
        await self.storage.delete(*staging_keys)
        await self.storage.delete_prefix(f"users/{user_id}/avatar/")
        await self.session.commit()

    async def update_settings(self, user_id: uuid.UUID, changes: SettingsUpdate) -> Settings:
        values = changes.model_dump(exclude_unset=True)
        if SWITCHES.keys() & values:
            # Before reading the switch: a concurrent on and off then can't both act on the same old value
            # (and leave the switch on with its consent withdrawn). `load` re-reads the locked row.
            await users.lock_settings(self.session, user_id)
        user = await self.load(user_id)
        now = datetime.now(UTC)
        turned_off = []
        for switch, (kind, version, _) in SWITCHES.items():
            on = values.get(switch)
            if on is None or on == getattr(user.settings, switch):
                continue
            setattr(user.settings, f"{switch}_changed_at", now)
            if on:  # DPDP: the consent the switch gives, with the notice version and the time
                await users.add_consent(self.session, user_id, kind, version, now)
            else:
                turned_off.append(switch)
        for field, value in values.items():
            setattr(user.settings, field, value)
        if turned_off:
            # Off withdraws the consent and deletes the account's copies (C8). The switch's UPDATE goes first,
            # so an upload in flight finishes before the delete and goes with the rest (users.switch_is_on).
            await self.session.flush()
            for switch in turned_off:
                kind, _, delete_copies = SWITCHES[switch]
                await users.withdraw_consent(self.session, user_id, kind, now)
                await delete_copies(self.session, user_id)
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
