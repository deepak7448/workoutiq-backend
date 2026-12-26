"""Accounts, sessions, codes, profile, settings, consents and audit (DATA_MODEL §1, §14)."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    LargeBinary,
    Numeric,
    SmallInteger,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, CITEXT, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, Timestamps, UuidPk, one_of

if TYPE_CHECKING:
    from app.models.programs import WorkoutPlan


def owner_fk() -> ForeignKey:
    """A user's private rows go when the user goes."""
    return ForeignKey("users.id", ondelete="CASCADE")


class User(UuidPk, Timestamps, Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'suspended', 'deleted')", name="status"),
        # The admin's Users list: newest first, keyset on (created_at, id).
        Index("ix_users_created_at_id", "created_at", "id"),
    )

    email: Mapped[str] = mapped_column(CITEXT, unique=True)
    email_verified_at: Mapped[datetime | None]
    # NULL until the email is verified (the password is set on the code screen, ARCHITECTURE §6.1) and for
    # Google/Apple-only accounts (phase 1b).
    password_hash: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="active")
    last_active_at: Mapped[datetime | None]
    deleted_at: Mapped[datetime | None]
    # When the database was last restored from a backup with this account in it (scripts/after_restore.py).
    restored_at: Mapped[datetime | None]

    # Every user query needs the role, and it is one small row: always joined.
    staff_role: Mapped["UserRole | None"] = relationship(lazy="joined", foreign_keys="UserRole.user_id")
    profile: Mapped["Profile"] = relationship(lazy="raise")
    settings: Mapped["UserSettings"] = relationship(lazy="raise")
    goals: Mapped["UserGoals | None"] = relationship(lazy="raise")


class UserRole(UuidPk, Timestamps, Base):
    """Staff only; one role per person. Everyone without a row is a plain `user`."""

    __tablename__ = "user_roles"
    __table_args__ = (CheckConstraint("role IN ('admin', 'content_editor', 'support')", name="role"),)

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk(), unique=True)
    role: Mapped[str] = mapped_column(Text)
    granted_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    # When they last opened the admin's notifications: newer ones are unread. NULL = never.
    notifications_seen_at: Mapped[datetime | None]


class AuthIdentity(UuidPk, Timestamps, Base):
    """Google / Apple sign-in links (phase 1b)."""

    __tablename__ = "auth_identities"
    __table_args__ = (
        UniqueConstraint("provider", "subject"),
        CheckConstraint("provider IN ('google', 'apple')", name="provider"),
        CheckConstraint("char_length(subject) <= 255", name="subject_length"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk(), index=True)
    provider: Mapped[str] = mapped_column(Text)
    subject: Mapped[str] = mapped_column(Text)


class RefreshToken(UuidPk, Base):
    """One row per user: one device signed in at a time (user decision 2026-12-10). A new sign-in, on any
    client, replaces the row and so signs the other device out (ARCHITECTURE §6.2)."""

    __tablename__ = "refresh_tokens"
    __table_args__ = (
        CheckConstraint("client IN ('mobile', 'admin')", name="client"),
        Index("ix_refresh_tokens_expires_at", "expires_at"),  # the retention sweep
    )

    # Unique on the user alone, across clients; (user_id, client) would allow one phone + one admin session.
    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk(), unique=True)
    # A new one on every sign-in; the tokens' `fam` claim.
    family_id: Mapped[uuid.UUID]
    client: Mapped[str] = mapped_column(Text)
    # SHA-256 of the live refresh token's jti. The token it replaced is recognised by deriving its successor
    # (`next_refresh_jti`), so one column is enough for the 15 s grace window.
    token_hash: Mapped[bytes] = mapped_column(LargeBinary)
    rotated_at: Mapped[datetime | None]
    # The sign-in's end, fixed at sign-in; refreshing doesn't extend it.
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    last_used_at: Mapped[datetime] = mapped_column(server_default=func.now())


class EmailCode(UuidPk, Base):
    """Sign-up, reset and change-email codes. Only an HMAC of each is kept (ARCHITECTURE §6.1 "OTP codes")."""

    __tablename__ = "email_codes"
    __table_args__ = (
        CheckConstraint("purpose IN ('verify_email', 'reset_password', 'change_email')", name="purpose"),
        Index("ix_email_codes_user_id_purpose_created_at", "user_id", "purpose", "created_at"),
        Index("ix_email_codes_expires_at", "expires_at"),  # the retention sweep
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk())
    purpose: Mapped[str] = mapped_column(Text)
    code_hmac: Mapped[bytes] = mapped_column(LargeBinary)
    expires_at: Mapped[datetime]
    attempts: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    used_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Profile(Timestamps, Base):
    __tablename__ = "profiles"
    __table_args__ = (
        CheckConstraint("char_length(full_name) <= 80", name="full_name_length"),
        CheckConstraint("height_cm BETWEEN 50 AND 272", name="height_cm_range"),
        CheckConstraint("gender IN ('male', 'female', 'prefer_not_to_say')", name="gender"),
        CheckConstraint("anatomical_model IN ('male', 'female')", name="anatomical_model"),
        CheckConstraint("units IN ('kg', 'lb')", name="units"),
        # The admin's Users search by name (`q=`, ILIKE).
        Index(
            "ix_profiles_full_name_trgm",
            "full_name",
            postgresql_using="gin",
            postgresql_ops={"full_name": "gin_trgm_ops"},
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk(), primary_key=True)
    full_name: Mapped[str | None] = mapped_column(Text)
    date_of_birth: Mapped[date | None]
    height_cm: Mapped[Decimal | None] = mapped_column(Numeric(4, 1))
    gender: Mapped[str | None] = mapped_column(Text)
    anatomical_model: Mapped[str] = mapped_column(Text, server_default="male")
    units: Mapped[str] = mapped_column(Text, server_default="kg")
    avatar_object_key: Mapped[str | None] = mapped_column(Text)
    # Export `active_program_id`; set in phase 5.
    active_plan_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workout_plans.id", ondelete="SET NULL"), index=True
    )

    active_plan: Mapped["WorkoutPlan | None"] = relationship(lazy="raise")


GOALS = (
    "muscle_building",
    "fat_loss",
    "strength",
    "general_fitness",
    "muscle_definition",
    "weight_maintenance",
)
EXPERIENCE = ("beginner", "intermediate", "advanced")
EQUIPMENT_PRESETS = ("full_gym", "home_dumbbells", "bodyweight_only")
DIET_TYPES = ("vegetarian", "non_vegetarian", "vegan")
DIET_MODIFIERS = ("high_protein", "budget_friendly", "quick_easy", "low_carb", "low_fat")


class UserGoals(Timestamps, Base):
    """The onboarding answers (onboarding.json fields); one row per person, written by PUT /v1/me/goals."""

    __tablename__ = "user_goals"
    __table_args__ = (
        one_of("goal", *GOALS),
        one_of("experience", *EXPERIENCE),
        one_of("equipment_preset", *EQUIPMENT_PRESETS),
        one_of("diet_type", *DIET_TYPES),
        CheckConstraint("days_per_week BETWEEN 1 AND 7", name="days_per_week"),
        CheckConstraint("workout_minutes BETWEEN 10 AND 240", name="workout_minutes"),
        CheckConstraint("char_length(activity_level) <= 32", name="activity_level_length"),
        CheckConstraint(
            "diet_modifiers <@ ARRAY['high_protein', 'budget_friendly', 'quick_easy', 'low_carb', 'low_fat']",
            name="diet_modifiers",
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk(), primary_key=True)
    goal: Mapped[str] = mapped_column(Text)
    experience: Mapped[str] = mapped_column(Text)
    activity_level: Mapped[str | None] = mapped_column(Text)
    days_per_week: Mapped[int] = mapped_column(SmallInteger)
    workout_minutes: Mapped[int] = mapped_column(SmallInteger)
    equipment_preset: Mapped[str] = mapped_column(Text)
    # Equipment keys, checked against `equipment.key` by the service (an array has no foreign key).
    equipment_ids: Mapped[list[str]] = mapped_column(ARRAY(Text))
    diet_type: Mapped[str | None] = mapped_column(Text)
    diet_modifiers: Mapped[list[str]] = mapped_column(ARRAY(Text))


class UserSettings(Timestamps, Base):
    __tablename__ = "user_settings"
    __table_args__ = (
        CheckConstraint("theme IN ('dark', 'light', 'system')", name="theme"),
        CheckConstraint("language = 'en'", name="language"),
        CheckConstraint("water_target_glasses BETWEEN 1 AND 60", name="water_target_glasses"),
        CheckConstraint("cardinality(saved_muscles) <= 200", name="saved_muscles"),
        CheckConstraint("jsonb_typeof(meal_plans) = 'object'", name="meal_plans"),
        CheckConstraint("cardinality(saved_programs) <= 200", name="saved_programs"),
        CheckConstraint("jsonb_typeof(program_days) = 'object'", name="program_days"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk(), primary_key=True)
    theme: Mapped[str] = mapped_column(Text, server_default="dark")
    language: Mapped[str] = mapped_column(Text, server_default="en")
    # "Save heart rate to your account", off by default (sync_privacy.json hr_sync.default).
    hr_to_account: Mapped[bool] = mapped_column(server_default="false")
    hr_to_account_changed_at: Mapped[datetime | None]
    # "Save activity to your account", off by default (DECISIONS D-8 option A).
    activity_to_account: Mapped[bool] = mapped_column(server_default="false")
    activity_to_account_changed_at: Mapped[datetime | None]
    # The person's own target in glasses of 250 ml; NULL: the app suggests one from their weight.
    water_target_glasses: Mapped[int | None] = mapped_column(SmallInteger)
    # Muscle keys, oldest first. Not checked against the catalogue: the app leaves out ones it doesn't know.
    saved_muscles: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    # The person's changes to the meal plans and their own meals (schemas/me.py PlanEdits).
    meal_plans: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    saved_programs: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    # The weekdays the person moved a program's routines to (schemas/me.py ProgramDays).
    program_days: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")


class UserConsent(UuidPk, Timestamps, Base):
    __tablename__ = "user_consents"
    __table_args__ = (
        one_of("kind", "terms", "privacy_notice", "heart_rate", "activity"),
        CheckConstraint("char_length(version) <= 20", name="version_length"),
        Index("ix_user_consents_user_id_kind", "user_id", "kind"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk())
    kind: Mapped[str] = mapped_column(Text)
    version: Mapped[str] = mapped_column(Text)
    accepted_at: Mapped[datetime] = mapped_column(server_default=func.now())
    withdrawn_at: Mapped[datetime | None]


# The audit entries a user page's Recent activity shows: all but page openings. Plain SQL, used by the partial
# index and by the query alike: with a bound parameter instead, a generic plan couldn't use the index.
NOT_A_PAGE_OPENING = "action <> 'user.view'"


class AuditLog(UuidPk, Base):
    """Append-only: a trigger refuses UPDATE and DELETE (migration 0001). No FK on the actor, so purging a
    user keeps the history."""

    __tablename__ = "audit_logs"
    __table_args__ = (
        CheckConstraint("char_length(action) <= 60", name="action_length"),
        CheckConstraint("char_length(target_type) <= 30", name="target_type_length"),
        CheckConstraint("char_length(target_id) <= 120", name="target_id_length"),
        # The admin's Audit list: newest first, keyset on (created_at, id).
        Index("ix_audit_logs_created_at_id", "created_at", "id"),
        # A user page's Recent activity: one account's newest entries. Page openings (`user.view`) are most
        # rows and never shown there, so they stay out of the index.
        Index(
            "ix_audit_logs_target_type_target_id_created_at",
            "target_type",
            "target_id",
            "created_at",
            postgresql_where=text(NOT_A_PAGE_OPENING),
        ),
    )

    actor_user_id: Mapped[uuid.UUID | None]
    actor_role: Mapped[str] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    target_type: Mapped[str] = mapped_column(Text)
    target_id: Mapped[str] = mapped_column(Text)
    target_version: Mapped[int | None]
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    request_id: Mapped[uuid.UUID | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
