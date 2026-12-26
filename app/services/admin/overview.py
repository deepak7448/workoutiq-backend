"""The admin's shared lookups, dashboard, audit log and (read-only) subscriptions (API.md §19)."""

import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import get_args
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import AdminPage
from app.models.auth import AuditLog
from app.repositories import admin as repo
from app.repositories import admin_content as content
from app.repositories import catalogue
from app.schemas import admin as out
from app.schemas.catalogue import Equipment, WorkoutCategory
from app.schemas.uploads import ImageType, VideoType
from app.services.meta import MetaService
from app.services.subscriptions import store_plans

ADMIN_ZONE = ZoneInfo(repo.ADMIN_TZ)
RECENT_AUDIT_ROWS = 6
# Opening a user's page is logged, but it isn't a change: the dashboard's Recent changes leaves it out (user
# 2026-12-24); All changes still lists it.
RECENT_HIDDEN_ACTIONS = ("user.view",)
DIET_TAGS = ["veg", "vegan", "egg", "non_veg"]
FEATURED_SLOTS = [
    out.FeaturedSlotRef(id="home_program", source="programs"),
    out.FeaturedSlotRef(id="explore_exercise", source="exercises"),
    out.FeaturedSlotRef(id="nutrition_food", source="foods"),
]
# Audit targets the admin labels itself (or that are people): no name from the server.
UNNAMED_TARGETS = frozenset({"user", "report", "configuration"})


def admin_today() -> date:
    return datetime.now(ADMIN_ZONE).date()


def start_of(day: date) -> datetime:
    """Midnight India time, as an instant."""
    return datetime.combine(day, time(), ADMIN_ZONE).astimezone(UTC)


def last_days(days: int) -> out.DateRange:
    """The last `days` India days, today included: the dashboard's and a user page's charts."""
    end = admin_today()
    return out.DateRange(days=days, start=end - timedelta(days=days - 1), end=end)


def instants(days: out.DateRange) -> tuple[datetime, datetime]:
    """[since, until) of those days, as instants."""
    return start_of(days.start), start_of(days.end + timedelta(days=1))


def daily_points(days: out.DateRange, per_day: dict[date, int]) -> list[out.SeriesPoint]:
    """One point per day of the range, oldest first, 0 for a day with nothing."""
    every_day = (days.start + timedelta(days=n) for n in range(days.days))
    return [out.SeriesPoint(date=day, value=per_day.get(day, 0)) for day in every_day]


def change_pct(now: int, before: int) -> float | None:
    """Growth from `before` to `now` in percent, to 1 decimal; None when there was nothing before."""
    if before == 0:
        return None
    return round((now - before) / before * 100, 1)


async def audit_rows(session: AsyncSession, entries: Sequence[AuditLog]) -> list[out.AuditRow]:
    """The entries with the names the server knows: one query per kind of name, whatever the count. Only
    staff actors are named: an app user's own actions (a password change) show no name."""
    who = await repo.staff_names(session, {e.actor_user_id for e in entries if e.actor_user_id})
    report_ids = {uuid.UUID(e.target_id) for e in entries if e.target_type == "report"}
    report_types = await repo.report_types(session, report_ids)
    featured = await content.featured_names(
        session, {uuid.UUID(e.target_id) for e in entries if e.target_type == "featured"}
    )
    by_kind: dict[str, dict[str, str]] = {}
    for kind in content.NAMED_KEYS:
        keys = {e.target_id for e in entries if e.target_type == kind}
        by_kind[kind] = await content.names_by_key(session, kind, keys)

    def target_name(entry: AuditLog) -> str | None:
        if entry.target_type in UNNAMED_TARGETS:
            return None
        deleted_name = entry.details.get("name")
        if entry.target_type == "featured":
            return featured.get(uuid.UUID(entry.target_id), deleted_name)
        names = by_kind.get(entry.target_type, {})
        return names.get(entry.target_id) or deleted_name or entry.target_id

    rows = []
    for entry in entries:
        report_type = report_types.get(uuid.UUID(entry.target_id)) if entry.target_type == "report" else None
        rows.append(
            out.AuditRow(
                id=entry.id,
                who=entry.actor_user_id,
                role=entry.actor_role,
                action=entry.action,
                target=out.AuditTarget(
                    type=entry.target_type,
                    id=entry.target_id,
                    version=entry.target_version,
                    name=entry.details.get("name"),
                ),
                when=entry.created_at,
                who_name=who.get(entry.actor_user_id) if entry.actor_user_id else None,
                target_name=target_name(entry),
                report=out.AuditReport(type=report_type) if report_type else None,
            )
        )
    return rows


class AdminOverviewService:
    def __init__(self, session: AsyncSession, meta: MetaService) -> None:
        self.session = session
        self.meta = meta

    async def lookups(self) -> out.Lookups:
        uploads = await self.meta.uploads()
        groups = await catalogue.muscle_groups(self.session)
        return out.Lookups(
            equipment=[
                Equipment(id=row.key, display_name=row.display_name)
                for row in await catalogue.equipment(self.session)
            ],
            groups=[
                out.MuscleGroupRef(id=g.key, display_name=g.display_name, order=g.sort_order) for g in groups
            ],
            workout_categories=[
                WorkoutCategory(
                    id=row.key,
                    name=row.name,
                    description=row.description,
                    level=row.level,
                    days_per_week=row.days_per_week,
                    equipment_note=row.equipment_note,
                )
                for row in await catalogue.workout_categories(self.session)
            ],
            exercise_categories=list(await content.exercise_categories(self.session)),
            food_categories=list(await content.food_categories(self.session)),
            diet_tags=DIET_TAGS,
            featured_slots=FEATURED_SLOTS,
            upload_limits=out.UploadLimits(
                image=out.ImageLimit(
                    types=list(get_args(ImageType)),
                    extensions=[".jpg", ".jpeg", ".png", ".webp"],
                    max_mb=uploads.image_max_mb,
                    min_px=uploads.image_min_px,
                ),
                video=out.VideoLimit(
                    types=list(get_args(VideoType)),
                    extensions=[".mp4", ".webm"],
                    max_mb=uploads.video_max_mb,
                    max_seconds=uploads.video_max_s,
                ),
            ),
            people={
                user_id: out.Person(name=name, role=role)
                for user_id, name, role in await repo.staff(self.session)
            },
            today=admin_today(),
        )

    async def dashboard(self, days: out.DashboardDays, show_recent: bool) -> out.DashboardData:
        """Real counts over the last `days` India days (today included); one query per group of numbers.
        "Daily active users" are the people who saved a workout that day (the server keeps no other per-day
        activity). The recent audit entries only for a caller who may read the audit log."""
        shown = last_days(days)
        since, until = instants(shown)
        previous = start_of(shown.start - timedelta(days=days))

        users, users_before = await repo.user_totals(self.session, since)
        exercises, exercises_before, missing_media, draft_exercises, media_files = await repo.exercise_totals(
            self.session, since
        )
        programs, programs_before, draft_programs = await repo.program_totals(self.session, since)
        groups, foods, open_reports = await repo.other_totals(self.session)
        workouts, workouts_before, people, people_before = await repo.workout_totals(
            self.session, previous, since, until
        )
        workouts_on: dict[date, int] = {}
        active_on: dict[date, int] = {}
        for day, count, active in await repo.workouts_per_day(self.session, since, until):
            workouts_on[day], active_on[day] = count, active

        return out.DashboardData(
            sample=False,
            range=shown,
            kpis=[
                out.Kpi(id="users", value=users, change_pct=change_pct(users, users_before)),
                out.Kpi(id="exercises", value=exercises, change_pct=change_pct(exercises, exercises_before)),
                out.Kpi(id="programs", value=programs, change_pct=change_pct(programs, programs_before)),
            ],
            attention=out.Attention(
                missing_media=missing_media,
                drafts=draft_exercises + draft_programs,
                open_reports=open_reports,
            ),
            series=[
                out.Series(
                    id="daily_active_users",
                    total=people,
                    change_pct=change_pct(people, people_before),
                    points=daily_points(shown, active_on),
                ),
                out.Series(
                    id="workouts_per_day",
                    total=workouts,
                    change_pct=change_pct(workouts, workouts_before),
                    points=daily_points(shown, workouts_on),
                ),
            ],
            content=out.ContentCounts(
                exercises=exercises,
                programs=programs,
                muscle_groups=groups,
                foods=foods,
                media_files=media_files,
            ),
            system=out.SystemStatus(database="ok"),
            recent=await self.recent_changes() if show_recent else [],
        )

    async def recent_changes(self) -> list[out.AuditRow]:
        entries = await repo.recent_audit(self.session, RECENT_AUDIT_ROWS, RECENT_HIDDEN_ACTIONS)
        return await audit_rows(self.session, entries)

    async def audit(self, params: out.AuditList) -> AdminPage[out.AuditRow]:
        page = await repo.audit_page(self.session, params)
        return page.with_items(await audit_rows(self.session, [row.AuditLog for row in page.items]))

    async def subscriptions(self, params: out.SubscriberList) -> out.SubscriptionsData:
        sandbox = await self.meta.sandbox_accounts()
        page = await repo.subscribers(self.session, params, sandbox)
        programs = await content.premium_programs(self.session)
        return out.SubscriptionsData(
            sample=False,
            plans=await store_plans(self.session),
            premium_programs=[out.ProgramRef(id=key, name=name) for key, name in programs],
            subscribers=page.with_items(
                [
                    out.Subscriber(
                        user_id=row.Subscription.user_id,
                        display_name=row.display_name,
                        store=row.Subscription.store,
                        product_key=row.product_key,
                        status=row.Subscription.status,
                        sandbox=row.Subscription.environment == "sandbox",
                        started_at=row.Subscription.started_at,
                        renews_on=row.Subscription.current_period_end
                        if row.access and row.Subscription.auto_renews
                        else None,
                        access_until=row.Subscription.current_period_end if row.access else None,
                    )
                    for row in page.items
                ]
            ),
        )
