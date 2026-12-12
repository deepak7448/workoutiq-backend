"""Admin API bodies for people and the overview screens (API.md §19, §20): lookups, dashboard, audit, users,
reports and subscriptions. Field names follow the admin's TypeScript types (workoutiq-admin
src/shared/lib/api/types.ts, src/shared/types/data.ts), camelCase ones included."""

import datetime as dt
import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.pagination import CataloguePage
from app.core.permissions import Role, StaffRole
from app.schemas.catalogue import Equipment, SearchText, WorkoutCategory
from app.schemas.subscriptions import SubscriptionPlan
from app.schemas.workouts import NO_NUL

UserStatus = Literal["active", "suspended"]
Plan = Literal["free", "premium"]
ReportType = Literal["content_error", "bug", "coach_answer"]
ReportStatus = Literal["open", "in_review", "resolved"]
FeaturedSlot = Literal["home_program", "explore_exercise", "nutrition_food"]
SubscriptionStatus = Literal["active", "in_grace", "on_hold", "cancelled", "expired", "refunded", "revoked"]


class CamelModel(BaseModel):
    """For the admin types with camelCase names: built by field name, sent by alias."""

    model_config = ConfigDict(validate_by_name=True)


# --- lookups ---


class MuscleGroupRef(BaseModel):
    id: str
    display_name: str
    order: int


class FeaturedSlotRef(BaseModel):
    id: FeaturedSlot
    source: Literal["programs", "exercises", "foods"]


class ImageLimit(BaseModel):
    """What the admin's file picker checks first; the server checks the bytes again (ARCHITECTURE §11a)."""

    types: list[str]
    extensions: list[str]
    max_mb: int
    min_px: int  # the shorter side


class VideoLimit(BaseModel):
    types: list[str]
    extensions: list[str]
    max_mb: int
    max_seconds: int


class GlbLimit(BaseModel):
    types: list[str]
    extensions: list[str]
    max_mb: int


class UploadLimits(BaseModel):
    image: ImageLimit
    video: VideoLimit
    glb: GlbLimit


class Person(BaseModel):
    name: str | None  # None until they set one (an email is never shown in its place)
    role: StaffRole


class Lookups(CamelModel):
    equipment: list[Equipment]
    groups: list[MuscleGroupRef]
    workout_categories: list[WorkoutCategory] = Field(alias="workoutCategories")
    exercise_categories: list[str] = Field(alias="exerciseCategories")
    food_categories: list[str] = Field(alias="foodCategories")
    diet_tags: list[str] = Field(alias="dietTags")
    featured_slots: list[FeaturedSlotRef] = Field(alias="featuredSlots")
    upload_limits: UploadLimits = Field(alias="uploadLimits")
    # Staff names for audit lines and report assignees (app users are not listed).
    people: dict[uuid.UUID, Person]
    today: dt.date  # India time, the admin's calendar


# --- audit ---


class AuditTarget(BaseModel):
    type: str
    id: str
    version: int | None = None
    # The name of something deleted (content only; never a person's).
    name: str | None = None


class AuditReport(BaseModel):
    type: ReportType


class AuditRow(BaseModel):
    """One audit entry with the names the server knows. No personal data: a user target has no name."""

    id: uuid.UUID
    who: uuid.UUID | None  # None: the system
    role: str
    action: str
    target: AuditTarget
    when: dt.datetime
    who_name: str | None
    target_name: str | None
    report: AuditReport | None


# --- dashboard ---


class Kpi(BaseModel):
    id: Literal["users", "active_this_week", "premium", "workouts_this_week"]
    value: int
    week: bool  # counted over this week


class Week(BaseModel):
    start: dt.date
    end: dt.date


class SeriesPoint(BaseModel):
    date: dt.date
    value: int


class Series(BaseModel):
    id: Literal["daily_active_users", "workouts_per_day"]
    points: list[SeriesPoint]


class DashboardData(BaseModel):
    sample: bool  # always false: real counts
    kpis: list[Kpi]
    week: Week
    series: list[Series]
    recent: list[AuditRow]


# --- users ---


class AdminUser(BaseModel):
    """No password, health detail or anything the person logged (PLAN.md v0.9)."""

    id: uuid.UUID
    display_name: str
    email: str
    plan: Plan
    status: UserStatus
    role: Role
    joined: dt.date
    last_active: dt.date | None
    workouts_logged: int


class UserFilters(BaseModel):
    # With an "@": the exact email (case does not matter); else part of the name.
    q: SearchText | None = None
    plan: Plan | None = None
    status: UserStatus | None = None
    role: Role | None = None


class StatusChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: UserStatus


class UserDelete(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The account's email, typed again to confirm.
    typed_email: Annotated[str, Field(max_length=320)]


# --- reports ---


class ReportTarget(BaseModel):
    type: str
    id: str


class ReportAbout(ReportTarget):
    name: str


class ReportView(BaseModel):
    id: uuid.UUID
    type: ReportType
    status: ReportStatus
    created: dt.datetime
    reporter_id: uuid.UUID | None  # None once the reporter deleted the account
    # The reported item; a coach answer's is the message; none for a bug.
    target: ReportTarget | None
    description: str
    note: str | None
    assigned_to: uuid.UUID | None
    platform: str | None
    app_version: str | None
    about: ReportAbout | None  # a catalogue target with its name
    reporter_name: str | None
    assignee_name: str | None


class ReportFilters(BaseModel):
    status: ReportStatus | None = None


ReportNoteText = Annotated[str, Field(max_length=1000, pattern=NO_NUL)]


class ReportStatusChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: ReportStatus
    note: ReportNoteText = ""  # resolving needs one (here or saved before)


class ReportNote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: ReportNoteText


# --- subscriptions (read only) ---


class Subscriber(BaseModel):
    user_id: uuid.UUID
    display_name: str
    store: Literal["google_play", "app_store"]
    product_key: str
    status: SubscriptionStatus
    # A store test purchase (App Review, testers), labelled as such in the admin.
    sandbox: bool
    started_at: dt.datetime
    renews_on: dt.datetime | None  # while it gives access and renews by itself
    access_until: dt.datetime | None  # while it gives access


class ProgramRef(BaseModel):
    id: str
    name: str


class SubscriptionsData(CamelModel):
    sample: bool  # always false
    plans: list[SubscriptionPlan]
    premium_programs: list[ProgramRef] = Field(alias="premiumPrograms")
    subscribers: CataloguePage[Subscriber]  # newest first
