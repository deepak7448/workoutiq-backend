"""The admin's shared lookups, dashboard, audit log and (read-only) subscriptions (API.md §19)."""

import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import get_args
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import AdminKeysetPage, AdminKeysetParams, CataloguePage, CatalogueParams
from app.models.auth import AuditLog
from app.repositories import admin as repo
from app.repositories import admin_content as content
from app.repositories import catalogue
from app.schemas import admin as out
from app.schemas.catalogue import Equipment, WorkoutCategory
from app.schemas.uploads import GlbType, ImageType, VideoType
from app.services.meta import MetaService
from app.services.subscriptions import store_plans

ADMIN_ZONE = ZoneInfo(repo.ADMIN_TZ)
# The dashboard's charts: the last two weeks, day by day (admin_demo.json analytics).
SERIES_DAYS = 14
RECENT_AUDIT_ROWS = 6
DIET_TAGS = ["veg", "vegan", "egg", "non_veg"]
FEATURED_SLOTS = [
    out.FeaturedSlotRef(id="home_program", source="programs"),
    out.FeaturedSlotRef(id="explore_exercise", source="exercises"),
    out.FeaturedSlotRef(id="nutrition_food", source="foods"),
]
# Audit targets the admin labels itself (or that are people): no name from the server.
UNNAMED_TARGETS = frozenset({"user", "report", "configuration", "anatomy"})


def admin_today() -> date:
    return datetime.now(ADMIN_ZONE).date()


def start_of(day: date) -> datetime:
    """Midnight India time, as an instant."""
    return datetime.combine(day, time(), ADMIN_ZONE).astimezone(UTC)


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
                glb=out.GlbLimit(
                    types=list(get_args(GlbType)), extensions=[".glb"], max_mb=uploads.glb_max_mb
                ),
            ),
            people={
                user_id: out.Person(name=name, role=role)
                for user_id, name, role in await repo.staff(self.session)
            },
            today=admin_today(),
        )

    async def dashboard(self, show_recent: bool) -> out.DashboardData:
        """Real counts; one query each. "Daily active users" counts the people who saved a workout that day
        (the server keeps no other per-day activity); `active_this_week` counts the people who used the app
        this week. The recent audit entries only for a caller who may read the audit log."""
        today = admin_today()
        week_start = today - timedelta(days=today.weekday())
        first_day = today - timedelta(days=SERIES_DAYS - 1)
        sandbox = await self.meta.sandbox_accounts()
        users, active = await repo.user_counts(self.session, start_of(week_start))
        per_day = {
            day: (count, people)
            for day, count, people in await repo.workouts_per_day(self.session, start_of(first_day))
        }
        days = [first_day + timedelta(days=n) for n in range(SERIES_DAYS)]
        return out.DashboardData(
            sample=False,
            kpis=[
                out.Kpi(id="users", value=users, week=False),
                out.Kpi(id="active_this_week", value=active, week=True),
                out.Kpi(id="premium", value=await repo.premium_count(self.session, sandbox), week=False),
                out.Kpi(
                    id="workouts_this_week",
                    value=sum(count for day, (count, _) in per_day.items() if day >= week_start),
                    week=True,
                ),
            ],
            week=out.Week(start=week_start, end=week_start + timedelta(days=6)),
            series=[
                out.Series(
                    id="daily_active_users",
                    points=[out.SeriesPoint(date=day, value=per_day.get(day, (0, 0))[1]) for day in days],
                ),
                out.Series(
                    id="workouts_per_day",
                    points=[out.SeriesPoint(date=day, value=per_day.get(day, (0, 0))[0]) for day in days],
                ),
            ],
            recent=await audit_rows(self.session, await repo.recent_audit(self.session, RECENT_AUDIT_ROWS))
            if show_recent
            else [],
        )

    async def audit(self, params: AdminKeysetParams) -> AdminKeysetPage[out.AuditRow]:
        page = await repo.audit_page(self.session, params)
        return AdminKeysetPage(
            items=await audit_rows(self.session, page.items), next_cursor=page.next_cursor, total=page.total
        )

    async def subscriptions(self, params: CatalogueParams) -> out.SubscriptionsData:
        sandbox = await self.meta.sandbox_accounts()
        page = await repo.subscribers(self.session, params, sandbox)
        programs = await content.premium_programs(self.session)
        return out.SubscriptionsData(
            sample=False,
            plans=await store_plans(self.session),
            premium_programs=[out.ProgramRef(id=key, name=name) for key, name in programs],
            subscribers=CataloguePage(
                items=[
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
                ],
                next_cursor=page.next_cursor,
                total=page.total,
            ),
        )
