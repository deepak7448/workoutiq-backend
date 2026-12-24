"""The `configuration` table (ARCHITECTURE §15): one row per key, seeded with the code's default
(`ensure_config_defaults`) and changed by the admin. A missing or invalid row falls back to the default.

Many requests need it (the workout limits, the daily caps), so each API process reads all rows at most once
a minute and keeps them checked and typed. A saved change shows at once in the process that saved it, and in
the others within `CACHE_TTL_S`."""

import asyncio
import time
import uuid
from collections.abc import Callable
from typing import Any

import structlog
from pydantic import BaseModel, TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.core.errors import AppError, field_error, fields_of
from app.core.messages import ErrorCode, FieldError
from app.models.configuration import ConfigKey
from app.repositories import configuration
from app.schemas.meta import (
    CONFIG_DEFAULTS,
    CONFIG_RULES,
    CONFIG_TYPES,
    EDITABLE_KEYS,
    AdminConfig,
    AppConfig,
    ClientNames,
    CoachLimits,
    ConfigValues,
    GrievanceContact,
    ImageSizes,
    Limits,
    OwnItems,
    Plans,
    PublicGrievanceContact,
    PublicLimits,
    PublicUploads,
    Retention,
    Rules,
    Uploads,
    check_rules,
)
from app.services import audit

log = structlog.get_logger()
CACHE_TTL_S = 60


def checked_model[M: BaseModel](
    model: type[M], saved: Any, default: dict[str, Any], key: str, rules: Rules
) -> M:
    """Field by field, so one bad number doesn't throw away the rest of a saved object: a field that fails,
    is missing or is unknown keeps its default."""
    fields = saved if isinstance(saved, dict) else {}
    clean = isinstance(saved, dict) and fields.keys() == default.keys()
    values: dict[str, Any] = {}
    for name, field in model.model_fields.items():
        section = field.annotation
        if isinstance(section, type) and issubclass(section, BaseModel):
            values[name] = checked_model(section, fields.get(name), default[name], f"{key}.{name}", rules)
            continue
        values[name] = default[name]
        if name not in fields:
            continue
        try:
            model.model_validate(default | {name: fields[name]}, context=rules)
        except ValidationError:
            clean = False
            continue
        values[name] = fields[name]
    try:
        checked_values = model.model_validate(values, context=rules)
    except ValidationError:
        # Each field passed beside the defaults, but not together (image_sizes: a thumbnail as big as a
        # saved smaller photo side): keep every default.
        warn_invalid(key)
        return model.model_validate(default, context=rules)
    if not clean:
        warn_invalid(key)
    return checked_values


def checked(value_type: Any, saved: Any, default: Any, key: str, rules: Rules) -> Any:
    if isinstance(value_type, type) and issubclass(value_type, BaseModel):
        return checked_model(value_type, saved, default, key, rules)
    adapter: TypeAdapter[Any] = TypeAdapter(value_type)
    try:
        return adapter.validate_python(saved, context=rules)
    except ValidationError:
        warn_invalid(key)
        return adapter.validate_python(default, context=rules)


def warn_invalid(key: str) -> None:
    # Without the value: it could be anything.
    log.warning("configuration_invalid", key=key)


async def ensure_config_defaults(conn: AsyncConnection) -> None:
    """A row with its default for every key that has none (`make seed`, API startup). Saved values stay."""
    await configuration.add_missing(conn, CONFIG_DEFAULTS)


class ConfigCache:
    """One per API process (app.state.configuration), with the code's defaults and rules."""

    def __init__(
        self, ttl_s: float = CACHE_TTL_S, clock: Callable[[], float] = time.monotonic, live: bool = False
    ) -> None:
        check_rules(CONFIG_RULES)
        self.live = live  # ENV=prod: settings meant for the live server only apply (sandbox purchases)
        self.rules: Rules = CONFIG_RULES
        self.defaults: dict[ConfigKey, Any] = CONFIG_DEFAULTS
        self.ttl_s = ttl_s
        self.clock = clock
        # Checks the defaults now, so a bad default fails at startup and not on a request.
        self.values = self.checked_values({})
        self.loaded_at: float | None = None
        # One read at a time: a slow read that started before an admin's save can't land after the fresh one
        # and hide the change for a minute, and requests arriving as the minute ends wait for one read.
        self.lock = asyncio.Lock()

    def checked_values(self, saved: dict[ConfigKey, Any]) -> dict[ConfigKey, Any]:
        values = {}
        for key in ConfigKey:
            default = self.defaults[key]
            values[key] = checked(CONFIG_TYPES[key], saved.get(key, default), default, key, self.rules)
        return values

    def is_fresh(self) -> bool:
        return self.loaded_at is not None and self.clock() - self.loaded_at < self.ttl_s

    async def get(self, session: AsyncSession) -> dict[ConfigKey, Any]:
        if not self.is_fresh():
            async with self.lock:
                if not self.is_fresh():  # another request may have read it while this one waited
                    await self.load(session)
        return self.values

    async def reload(self, session: AsyncSession) -> dict[ConfigKey, Any]:
        """Now, whatever the age: the admin reads and saves with it."""
        async with self.lock:
            await self.load(session)
        return self.values

    async def load(self, session: AsyncSession) -> None:
        self.values = self.checked_values(await configuration.saved_values(session))
        self.loaded_at = self.clock()


class MetaService:
    def __init__(self, session: AsyncSession, cache: ConfigCache) -> None:
        self.session = session
        self.cache = cache

    async def app_config(self, *, google_login: bool) -> AppConfig:
        values = await self.cache.get(self.session)
        contact: GrievanceContact | None = values[ConfigKey.GRIEVANCE_CONTACT]
        public_contact = (
            PublicGrievanceContact.model_validate(contact, from_attributes=True) if contact else None
        )
        return AppConfig(
            coach_enabled=values[ConfigKey.COACH_ENABLED],
            form_check_enabled=values[ConfigKey.FORM_CHECK_ENABLED],
            google_login=google_login,
            maintenance_message=values[ConfigKey.MAINTENANCE_MESSAGE],
            min_app_version=values[ConfigKey.MIN_APP_VERSION],
            grievance_contact=public_contact,
            limits=PublicLimits(workout=values[ConfigKey.LIMITS].workout),
            plans=values[ConfigKey.PLANS],
            uploads=PublicUploads(
                photo_max_mb=values[ConfigKey.UPLOADS].photo_max_mb,
                max_photos_total=values[ConfigKey.UPLOADS].max_photos_total,
                new_photos=values[ConfigKey.LIMITS].daily.new_photos,
            ),
        )

    async def limits(self) -> Limits:
        limits: Limits = (await self.cache.get(self.session))[ConfigKey.LIMITS]
        return limits

    async def image_sizes(self) -> ImageSizes:
        sizes: ImageSizes = (await self.cache.get(self.session))[ConfigKey.IMAGE_SIZES]
        return sizes

    async def plans(self) -> Plans:
        plans: Plans = (await self.cache.get(self.session))[ConfigKey.PLANS]
        return plans

    async def uploads(self) -> Uploads:
        uploads: Uploads = (await self.cache.get(self.session))[ConfigKey.UPLOADS]
        return uploads

    async def coach_enabled(self) -> bool:
        enabled: bool = (await self.cache.get(self.session))[ConfigKey.COACH_ENABLED]
        return enabled

    async def coach_limits(self) -> CoachLimits:
        limits: CoachLimits = (await self.cache.get(self.session))[ConfigKey.COACH]
        return limits

    async def sandbox_purchases_count_for(self, user_id: uuid.UUID) -> bool:
        """Whether a store sandbox (test) purchase gives this person Premium: always off the live server; on
        it (ENV=prod) only for the accounts the admin lists (user decision 2026-12-11)."""
        accounts = await self.sandbox_accounts()
        return accounts is None or user_id in accounts

    async def sandbox_accounts(self) -> list[uuid.UUID] | None:
        """The accounts whose store test purchases give Premium; None off the live server (everyone)."""
        if not self.cache.live:
            return None
        accounts: list[str] = (await self.cache.get(self.session))[ConfigKey.SANDBOX_PURCHASE_ACCOUNTS]
        return [uuid.UUID(account) for account in accounts]

    async def retention(self) -> Retention:
        retention: Retention = (await self.cache.get(self.session))[ConfigKey.RETENTION]
        return retention

    async def own_items(self) -> OwnItems:
        own_items: OwnItems = (await self.cache.get(self.session))[ConfigKey.OWN_ITEMS]
        return own_items

    async def grievance_contact(self) -> GrievanceContact | None:
        contact: GrievanceContact | None = (await self.cache.get(self.session))[ConfigKey.GRIEVANCE_CONTACT]
        return contact

    async def client_names(self) -> ClientNames:
        names: ClientNames = (await self.cache.get(self.session))[ConfigKey.CLIENT_NAMES]
        return names

    # --- admin (API.md §19 config.*) ---

    async def admin_config(self) -> AdminConfig:
        """Read fresh, so the admin never edits a value another process changed a moment ago."""
        values = await self.cache.reload(self.session)
        rules = self.cache.rules
        return AdminConfig(
            values=ConfigValues(**{key: values[ConfigKey(key)] for key in ConfigValues.model_fields}),
            limits_ranges=rules["limits_ranges"],
            maintenance_message_max_chars=rules["maintenance_message_max_chars"],
            client_name_max_chars=rules["client_name_max_chars"],
            client_name_pattern=rules["client_name_pattern"],
            maintenance_message_forbidden_pattern=rules["maintenance_message_forbidden_pattern"],
            min_app_version_pattern=rules["min_app_version_pattern"],
            sandbox_purchase_accounts_max=rules["sandbox_purchase_accounts_max"],
        )

    async def set_config(
        self, actor_id: uuid.UUID | None, role: str, key: ConfigKey, value: Any
    ) -> AdminConfig:
        """An admin's edit, or the `python -m app.seed --set` command (`actor_id` None, role `system`)."""
        if key not in EDITABLE_KEYS:
            raise field_error("key", FieldError.FIELD_INVALID)
        if key == ConfigKey.GRIEVANCE_CONTACT and value is None:
            # Production won't start without it, so once set it can be changed but not cleared.
            raise field_error("value", FieldError.FIELD_REQUIRED)
        adapter: TypeAdapter[Any] = TypeAdapter(CONFIG_TYPES[key])
        try:
            # Strict: the admin sends JSON of the right types ("1" is not a number, "yes" not a bool).
            typed = adapter.validate_python(value, strict=True, context=self.cache.rules)
        except ValidationError as exc:
            raise AppError(ErrorCode.VALIDATION_FAILED, fields=fields_of(exc.errors(), (key,))) from None
        new = adapter.dump_python(typed, mode="json")
        saved = await configuration.saved_for_update(self.session, key)
        old = self.cache.defaults[key] if saved is None else saved
        await configuration.save(self.session, key, new, actor_id)
        await audit.record(
            self.session,
            actor_user_id=actor_id,
            actor_role=role,
            action="config.set",
            target_type="configuration",
            target_id=key,
            details=audit_details(key, old, new),
        )
        await self.session.commit()
        return await self.admin_config()


def audit_details(key: ConfigKey, old: Any, new: Any) -> dict[str, Any]:
    """Settings aren't personal data, so both values go in the audit, except the grievance contact's: it
    names a person and their email, and the audit log is kept 2 years, so only the changed field names."""
    if key != ConfigKey.GRIEVANCE_CONTACT:
        return {"old": old, "new": new}
    before = old or {}
    return {"changed": sorted(name for name in new if before.get(name) != new[name])}


async def require_grievance_contact(session: AsyncSession, cache: ConfigCache) -> None:
    """Production start: the privacy screen must name who answers privacy requests (DPDP, DECISIONS D-11).
    Set it with `python -m app.seed --set grievance_contact '{…}'` before the first start."""
    if await MetaService(session, cache).grievance_contact() is None:
        raise RuntimeError("grievance_contact is not set; ENV=prod needs it (python -m app.seed --set)")
