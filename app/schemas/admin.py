"""Admin API bodies for people and the overview screens (API.md §19, §20): lookups, dashboard, audit, users,
reports and subscriptions. Field names follow the admin's TypeScript types (workoutiq-admin
src/shared/lib/api/types.ts, src/shared/types/data.ts), camelCase ones included."""

import datetime as dt
import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from app.core.pagination import AdminListParams, AdminPage
from app.core.permissions import Role, StaffRole
from app.schemas.catalogue import Equipment, SearchText, WorkoutCategory
from app.schemas.subscriptions import SubscriptionPlan
from app.schemas.workouts import NO_NUL

UserStatus = Literal["active", "suspended"]
Plan = Literal["free", "premium"]
# When someone last used the app: within 7 or 30 days, more than 30 days ago (or never), or never.
LastActive = Literal["7d", "30d", "over_30d", "never"]
ReportType = Literal["content_error", "bug", "coach_answer"]
ReportStatus = Literal["open", "in_review", "resolved"]
FeaturedSlot = Literal["home_program", "explore_exercise", "nutrition_food"]
# An admin list's sort direction; the admin sends it with `sort`.
Order = Literal["asc", "desc"]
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


class UploadLimits(BaseModel):
    image: ImageLimit
    video: VideoLimit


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


class AuditList(AdminListParams):
    sort: Literal["when", "who", "role"] = "when"
    order: Order = "desc"


# --- dashboard ---


# The ranges the dashboard offers, in days (a protocol bound with the admin's range picker). A query string is
# text, and Pydantic matches an int Literal strictly, so it is made a number first.
DashboardDays = Annotated[Literal[7, 14, 30, 90], BeforeValidator(int)]
# A user page's training chart: a person's daily counts beyond a month aren't needed (review 2026-12-25).
ActivityDays = Annotated[Literal[7, 14, 30], BeforeValidator(int)]


class DateRange(BaseModel):
    days: int
    start: dt.date
    end: dt.date  # today, India time


class Kpi(BaseModel):
    id: Literal["users", "exercises", "programs"]
    value: int  # live now
    change_pct: float | None  # growth over the range; null when there were none at its start


class Attention(BaseModel):
    missing_media: int  # live exercises with no media file
    drafts: int  # draft exercises and programs
    open_reports: int  # not resolved


class SeriesPoint(BaseModel):
    date: dt.date
    value: int


class Series(BaseModel):
    id: Literal["daily_active_users", "workouts_per_day"]
    total: int  # over the range: distinct people, or workouts
    change_pct: float | None  # vs the range before; null when that was 0
    points: list[SeriesPoint]


class ContentCounts(BaseModel):
    exercises: int
    programs: int
    muscle_groups: int
    foods: int
    media_files: int


class SystemStatus(BaseModel):
    database: Literal["ok"]  # the counts were read; a down database fails the whole request


class DashboardData(BaseModel):
    sample: bool  # always false: real counts
    range: DateRange
    kpis: list[Kpi]
    attention: Attention
    series: list[Series]
    content: ContentCounts
    system: SystemStatus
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


class UserList(AdminListParams):
    # With an "@": the exact email (case does not matter); else part of the name.
    q: SearchText | None = None
    plan: Plan | None = None
    status: UserStatus | None = None
    role: Role | None = None
    last_active: LastActive | None = None
    sort: Literal["name", "email", "plan", "status", "role", "joined", "last_active", "workouts"] = "joined"
    order: Order = "desc"


class UsersSummary(BaseModel):
    total: int
    active_7d: int  # used the app within the last 7 days (the list's `last_active=7d`)
    premium: int
    suspended: int


class StatusChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: UserStatus


class RoleChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Role  # `user` takes the staff role away


class UserDelete(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The account's email, typed again to confirm.
    typed_email: Annotated[str, Field(max_length=320)]


class TrainingTotals(BaseModel):
    """Counts only: never a workout, exercise, weight or health value (user 2026-12-25)."""

    workouts: int  # in the range
    plans_followed: int  # catalogue programs with at least one workout logged from them, ever
    active_days: int  # days in the range with a workout
    minutes: int  # the range's workout durations as the phone synced them, rounded


class UserEvent(BaseModel):
    # An audit action on the account (`user.suspend`, `user.role`, `password.reset`…) or `sign_in`.
    action: str
    when: dt.datetime
    by: Literal["staff", "self", "system"]
    who_name: str | None  # the staff member's name; None for anyone else, or staff without a name


class UserActivity(BaseModel):
    range: DateRange
    totals: TrainingTotals
    points: list[SeriesPoint]  # workouts per day, every day of the range, oldest first
    recent: list[UserEvent]  # newest first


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


class ReportList(AdminListParams):
    status: ReportStatus | None = None
    type: ReportType | None = None
    sort: Literal["created", "type", "about", "status", "assigned"] = "created"
    order: Order = "desc"


class ReportsSummary(BaseModel):
    open: int
    assigned_to_me: int  # open or in review, assigned to the caller
    resolved_7d: int  # resolved within the last 7 days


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
    subscribers: AdminPage[Subscriber]  # newest first unless sorted


class SubscriberList(AdminListParams):
    sort: Literal["user", "product", "store", "started", "renews", "status"] = "started"
    order: Order = "desc"


# --- the top bar: search and notifications ---

SearchType = Literal["user", "exercise", "program", "food", "muscle"]
# At least 2 characters: one matches nearly everything.
SearchQuery = Annotated[str, Field(min_length=2, max_length=80, pattern=r"^[^\x00]+$")]


class SearchHit(BaseModel):
    type: SearchType
    id: str  # a user's uuid, else the catalogue key
    title: str
    subtitle: str | None


NotificationKind = Literal["report_new", "video_ready", "video_rejected"]


class AdminNotification(BaseModel):
    id: uuid.UUID  # the report's or the upload's
    kind: NotificationKind
    at: dt.datetime
    unread: bool
    target_id: str  # the report's id, or the exercise's key
    name: str | None  # the exercise's name (videos); null for reports
    # The report's type, or why a video was refused (an error code); null for a ready video.
    detail: str | None


class NotificationsPage(AdminPage[AdminNotification]):
    unread: int  # of every notification, not only this page's


class NotificationList(AdminListParams):
    pass
