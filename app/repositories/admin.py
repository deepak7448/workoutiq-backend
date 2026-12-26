"""Admin reads and writes about people: users, staff names, audit, reports, subscribers and the dashboard
counts. Lists select only the columns they show; anything per row (workout counts, names) is one more query
for the whole page, never one per row."""

import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Row,
    Text,
    and_,
    case,
    cast,
    delete,
    exists,
    func,
    literal,
    not_,
    null,
    or_,
    select,
    text,
    true,
    union_all,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import AdminListParams, AdminPage
from app.models.admin import UserReport
from app.models.auth import NOT_A_PAGE_OPENING, AuditLog, Profile, RefreshToken, User, UserRole
from app.models.billing import Subscription, SubscriptionProduct
from app.models.catalogue import Exercise, ExerciseMedia, MediaUpload, MuscleGroup
from app.models.coach import CoachMessage
from app.models.nutrition import NutritionFood
from app.models.programs import WorkoutPlan, WorkoutPlanRoutine
from app.models.workouts import UserWorkout
from app.repositories.admin_content import NAMED_KEYS
from app.repositories.admin_lists import NEVER, keyset_page
from app.repositories.subscriptions import gives_access
from app.schemas.admin import AuditList, ReportList, SubscriberList, UserList

# India time: the admin's days and weeks (admin_demo.json analytics "IST").
ADMIN_TZ = "Asia/Kolkata"


def gives_access_now(sandbox_accounts: list[uuid.UUID] | None) -> ColumnElement[bool]:
    """A subscription row gives access now (DATA_MODEL §13). A store test purchase counts for everyone off
    the live server (`sandbox_accounts` None), else only for those ids."""
    sandbox_ok = true() if sandbox_accounts is None else Subscription.user_id.in_(sandbox_accounts)
    return and_(gives_access(True), or_(Subscription.environment == "production", sandbox_ok))


def premium(sandbox_accounts: list[uuid.UUID] | None) -> ColumnElement[bool]:
    """The user of the outer query is Premium now."""
    return exists().where(Subscription.user_id == User.id, gives_access_now(sandbox_accounts))


def app_users() -> ColumnElement[bool]:
    """Signed-up, verified and not deleted (an unfinished sign-up holds only an email)."""
    return and_(User.status != "deleted", User.email_verified_at.is_not(None))


# --- users ---


def user_columns(sandbox_accounts: list[uuid.UUID] | None) -> Any:
    return select(
        User.id,
        User.email,
        User.status,
        User.created_at,
        User.last_active_at,
        Profile.full_name,
        UserRole.role,
        premium(sandbox_accounts).label("premium"),
    ).select_from(
        User.__table__.outerjoin(Profile, Profile.user_id == User.id).outerjoin(
            UserRole, UserRole.user_id == User.id
        )
    )


def user_sorts(sandbox_accounts: list[uuid.UUID] | None) -> dict[str, Any]:
    """The Users table's sortable columns but `workouts`, as it shows them (never NULL, for keyset)."""
    return {
        "name": func.coalesce(Profile.full_name, User.email),
        "email": User.email,
        "plan": premium(sandbox_accounts),
        "status": User.status,
        "role": func.coalesce(UserRole.role, "user"),
        "joined": User.created_at,
        "last_active": func.coalesce(User.last_active_at, NEVER),
    }


def last_active_is(value: str, now: datetime) -> ColumnElement[bool]:
    """The Users list's `last_active` filter (LastActive)."""
    if value == "never":
        return User.last_active_at.is_(None)
    if value == "over_30d":
        return or_(User.last_active_at.is_(None), User.last_active_at < now - timedelta(days=30))
    days = 7 if value == "7d" else 30
    return User.last_active_at >= now - timedelta(days=days)


def user_matches(q: str) -> ColumnElement[bool]:
    """The Users list's `q` (and the top bar's search): with an "@" the exact email, else part of the name.
    The query must join Profile."""
    if "@" in q:
        return User.email == q  # citext: any case; the unique index
    escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return Profile.full_name.ilike(f"%{escaped}%")  # ILIKE, not lower() LIKE: the trigram index


async def users(
    session: AsyncSession, params: UserList, sandbox_accounts: list[uuid.UUID] | None
) -> AdminPage[Row[Any]]:
    """Keyset on (the sort, id), with the total for these filters."""
    query = user_columns(sandbox_accounts).where(app_users())
    if params.q:
        query = query.where(user_matches(params.q))
    if params.status:
        query = query.where(User.status == params.status)
    if params.role == "user":
        query = query.where(UserRole.role.is_(None))
    elif params.role:
        query = query.where(UserRole.role == params.role)
    if params.plan:
        is_premium = premium(sandbox_accounts)
        query = query.where(is_premium if params.plan == "premium" else not_(is_premium))
    if params.last_active:
        query = query.where(last_active_is(params.last_active, datetime.now(UTC)))
    if params.sort == "workouts":
        # One grouped count joined in: a count per user inside the sort was 6x slower (100k users).
        counts = select(UserWorkout.user_id, func.count().label("n")).group_by(UserWorkout.user_id).subquery()
        query = query.outerjoin(counts, counts.c.user_id == User.id)
        sort = func.coalesce(counts.c.n, 0)
    else:
        sort = user_sorts(sandbox_accounts)[params.sort]
    return await keyset_page(session, query, sort, User.id, params, params.order == "desc")


async def user(
    session: AsyncSession, user_id: uuid.UUID, sandbox_accounts: list[uuid.UUID] | None
) -> Row[Any] | None:
    query = user_columns(sandbox_accounts).where(app_users(), User.id == user_id)
    return (await session.execute(query)).first()


async def workout_counts(session: AsyncSession, user_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, int]:
    """One grouped count for a page of users (ix_user_workouts_user_id_started_at_id)."""
    if not user_ids:
        return {}
    query = (
        select(UserWorkout.user_id, func.count())
        .where(UserWorkout.user_id.in_(user_ids))
        .group_by(UserWorkout.user_id)
    )
    return {user_id: count for user_id, count in await session.execute(query)}


async def workouts_by_day(
    session: AsyncSession, user_id: uuid.UUID, since: datetime, until: datetime
) -> list[tuple[date, int, int]]:
    """(India day, workouts, seconds trained) of one person's workouts started in [since, until)
    (ix_user_workouts_user_id_started_at_id)."""
    day = func.date(func.timezone(ADMIN_TZ, UserWorkout.started_at)).label("day")
    query = (
        select(day, func.count(), func.sum(UserWorkout.duration_s))
        .where(
            UserWorkout.user_id == user_id, UserWorkout.started_at >= since, UserWorkout.started_at < until
        )
        .group_by(day)
    )
    return [(row[0], row[1], row[2]) for row in await session.execute(query)]


async def programs_followed(session: AsyncSession, user_id: uuid.UUID) -> int:
    """Catalogue programs with at least one of the person's workouts logged from their routines. Only program
    routines have a `key`, and a removed one is archived, so its key still names its program."""
    query = (
        select(func.count(func.distinct(WorkoutPlanRoutine.plan_id)))
        .select_from(UserWorkout)
        .join(WorkoutPlanRoutine, WorkoutPlanRoutine.key == UserWorkout.routine_ref)
        .where(UserWorkout.user_id == user_id)
    )
    return await session.scalar(query) or 0


async def account_events(session: AsyncSession, user_id: uuid.UUID, limit: int) -> Sequence[AuditLog]:
    """The newest audit entries about this account, but page openings: the partial index
    ix_audit_logs_target_type_target_id_created_at, whose WHERE is this query's `action` filter."""
    query = (
        select(AuditLog)
        .where(
            AuditLog.target_type == "user",
            AuditLog.target_id == str(user_id),
            text(NOT_A_PAGE_OPENING),
        )
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .limit(limit)
    )
    return (await session.scalars(query)).all()


async def last_sign_in(session: AsyncSession, user_id: uuid.UUID) -> datetime | None:
    """When the person's current (or last, until the sweep removes it) sign-in began: the one refresh token
    row is replaced on every sign-in."""
    return await session.scalar(select(RefreshToken.created_at).where(RefreshToken.user_id == user_id))


async def users_for_update(session: AsyncSession, user_ids: set[uuid.UUID]) -> dict[uuid.UUID, User]:
    """Locks these accounts (app users and staff, not deleted) in id order and reads them fresh, so two staff
    members acting on each other at once wait for each other instead of both passing their checks."""
    query = (
        select(User)
        .where(User.id.in_(user_ids), app_users())
        .order_by(User.id)
        .with_for_update(of=User)
        .execution_options(populate_existing=True)
    )
    return {row.id: row for row in await session.scalars(query)}


async def staff_roles(session: AsyncSession, user_ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    """The staff roles among these accounts; app users are missing."""
    query = select(UserRole.user_id, UserRole.role).where(UserRole.user_id.in_(user_ids))
    return {user_id: role for user_id, role in await session.execute(query)}


async def set_role(session: AsyncSession, user_id: uuid.UUID, role: str, granted_by: uuid.UUID) -> None:
    """`user` removes the staff row; a staff role adds or replaces it (one row per person)."""
    if role == "user":
        await session.execute(delete(UserRole).where(UserRole.user_id == user_id))
        return
    upsert = insert(UserRole).values(user_id=user_id, role=role, granted_by=granted_by)
    await session.execute(
        upsert.on_conflict_do_update(
            index_elements=[UserRole.user_id],
            set_={"role": role, "granted_by": granted_by, "updated_at": func.now()},
        )
    )


# --- staff names ---


async def staff(session: AsyncSession) -> Sequence[Row[uuid.UUID, str | None, str]]:
    """(id, name, role) of every staff account; no name until they set one (never their email)."""
    query = (
        select(User.id, Profile.full_name, UserRole.role)
        .join(UserRole, UserRole.user_id == User.id)
        .outerjoin(Profile, Profile.user_id == User.id)
        .order_by(User.id)
    )
    return (await session.execute(query)).all()


async def staff_names(session: AsyncSession, user_ids: set[uuid.UUID]) -> dict[uuid.UUID, str | None]:
    """Names of the staff accounts among these ids, in one query; app users are left out (audit lines and
    assignees never name an app user)."""
    if not user_ids:
        return {}
    query = (
        select(User.id, Profile.full_name)
        .join(UserRole, UserRole.user_id == User.id)
        .outerjoin(Profile, Profile.user_id == User.id)
        .where(User.id.in_(user_ids))
    )
    return {user_id: name for user_id, name in await session.execute(query)}


async def names(session: AsyncSession, user_ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    """Display names (the email when no name is set) of these accounts, in one query; a closed account
    (deleted, its data not erased yet) has none."""
    if not user_ids:
        return {}
    query = (
        select(User.id, func.coalesce(Profile.full_name, User.email))
        .outerjoin(Profile, Profile.user_id == User.id)
        .where(User.id.in_(user_ids), User.status != "deleted")
    )
    return {user_id: name for user_id, name in await session.execute(query)}


# --- audit ---


async def audit_page(session: AsyncSession, params: AuditList) -> AdminPage[Row[Any]]:
    """Rows of (AuditLog, sort value, id). By `when`: ix_audit_logs_created_at_id."""
    query = select(AuditLog)
    sort: Any
    if params.sort == "who":
        # The few staff names joined in: a name lookup per entry inside the sort was 13x slower (200k rows).
        # Only staff are named, as in the list.
        names = select(UserRole.user_id, Profile.full_name).join(Profile, Profile.user_id == UserRole.user_id)
        staff = names.subquery()
        query = query.outerjoin(staff, staff.c.user_id == AuditLog.actor_user_id)
        sort = func.coalesce(staff.c.full_name, "")
    else:
        sort = AuditLog.created_at if params.sort == "when" else AuditLog.actor_role
    return await keyset_page(session, query, sort, AuditLog.id, params, params.order == "desc")


async def recent_audit(session: AsyncSession, limit: int, hide: Sequence[str] = ()) -> Sequence[AuditLog]:
    """The newest entries, leaving out the `hide` actions (ix_audit_logs_created_at_id, read newest first)."""
    query = select(AuditLog).order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(limit)
    if hide:
        query = query.where(AuditLog.action.not_in(hide))
    return (await session.scalars(query)).all()


async def report_types(session: AsyncSession, report_ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not report_ids:
        return {}
    query = select(UserReport.id, UserReport.type).where(UserReport.id.in_(report_ids))
    return {report_id: kind for report_id, kind in await session.execute(query)}


# --- dashboard ---


def live_at(added: Any, removed: Any, moment: datetime) -> ColumnElement[bool]:
    """The row was there at `moment`: added before it and not yet removed."""
    return and_(added < moment, or_(removed.is_(None), removed >= moment))


async def user_totals(session: AsyncSession, since: datetime) -> Row[int, int]:
    """(app users now, app users at `since`); staff are not counted. An app user starts at verification and
    ends at deletion; a purged account has left the table, so it counts in neither."""
    staff_role = exists().where(UserRole.user_id == User.id)
    query = select(
        func.count().filter(app_users()),
        func.count().filter(live_at(User.email_verified_at, User.deleted_at, since)),
    ).where(User.email_verified_at.is_not(None), not_(staff_role))
    return (await session.execute(query)).one()


async def exercise_totals(session: AsyncSession, since: datetime) -> Row[int, int, int, int, int]:
    """(live now, live at `since`, live without a media file, live drafts, media files of live exercises).
    Exercises are archived, never deleted, and never come back, so `archived_at` dates the removal."""
    files = (
        select(ExerciseMedia.exercise_id, func.count().label("count"))
        .where(ExerciseMedia.status == "ready")  # a slot is `ready` exactly while it has a current file
        .group_by(ExerciseMedia.exercise_id)
        .subquery()
    )
    live = Exercise.archived_at.is_(None)
    query = (
        select(
            func.count().filter(live),
            func.count().filter(live_at(Exercise.created_at, Exercise.archived_at, since)),
            func.count().filter(live, files.c.count.is_(None)),
            func.count().filter(live, Exercise.status == "draft"),
            func.coalesce(func.sum(files.c.count).filter(live), 0),
        )
        .select_from(Exercise)
        .outerjoin(files, files.c.exercise_id == Exercise.id)
    )
    return (await session.execute(query)).one()


async def program_totals(session: AsyncSession, since: datetime) -> Row[int, int, int]:
    """(live catalogue programs now, at `since`, live drafts); archived like exercises."""
    live = WorkoutPlan.archived_at.is_(None)
    query = select(
        func.count().filter(live),
        func.count().filter(live_at(WorkoutPlan.created_at, WorkoutPlan.archived_at, since)),
        func.count().filter(live, WorkoutPlan.status == "draft"),
    ).where(WorkoutPlan.kind == "program")
    return (await session.execute(query)).one()


async def other_totals(session: AsyncSession) -> Row[int, int, int]:
    """(live muscle groups, built-in and custom; live foods; reports not resolved), in one round trip."""

    def counted(model: Any, *where: ColumnElement[bool]) -> Any:
        return select(func.count()).select_from(model).where(*where).scalar_subquery()

    query = select(
        counted(MuscleGroup, MuscleGroup.archived_at.is_(None)),
        counted(NutritionFood, NutritionFood.archived_at.is_(None)),
        counted(UserReport, UserReport.status != "resolved"),
    )
    return (await session.execute(query)).one()


async def workouts_per_day(
    session: AsyncSession, since: datetime, until: datetime
) -> list[tuple[date, int, int]]:
    """(India day, workouts, people who saved one) for workouts started in [since, until)
    (ix_user_workouts_started_at)."""
    day = func.date(func.timezone(ADMIN_TZ, UserWorkout.started_at)).label("day")
    query = (
        select(day, func.count(), func.count(func.distinct(UserWorkout.user_id)))
        .where(UserWorkout.started_at >= since, UserWorkout.started_at < until)
        .group_by(day)
    )
    return [(row[0], row[1], row[2]) for row in await session.execute(query)]


async def workout_totals(
    session: AsyncSession, previous: datetime, since: datetime, until: datetime
) -> Row[int, int, int, int]:
    """(workouts in [since, until), in [previous, since), distinct people who saved one in each), one pass."""
    current = UserWorkout.started_at >= since
    people = func.count(func.distinct(UserWorkout.user_id))
    query = select(
        func.count().filter(current),
        func.count().filter(~current),
        people.filter(current),
        people.filter(~current),
    ).where(UserWorkout.started_at >= previous, UserWorkout.started_at < until)
    return (await session.execute(query)).one()


# --- reports ---


async def add_report(session: AsyncSession, report: UserReport) -> None:
    session.add(report)
    await session.flush()


# The admin's order of report statuses (its STATUSES), for sorting by status.
REPORT_STATUS_RANK = {"open": 0, "in_review": 1, "resolved": 2}


def report_sorts() -> dict[str, Any]:
    """The Reports table's sortable columns, as it shows them (never NULL, for keyset)."""

    def item_name(kind: str) -> Any:
        key, name = NAMED_KEYS[kind]
        return select(name).where(key == UserReport.target_id).scalar_subquery()

    about = case(
        *((UserReport.target_type == kind, item_name(kind)) for kind in ("exercise", "food", "program"))
    )
    assignee = select(Profile.full_name).where(Profile.user_id == UserReport.assigned_to).scalar_subquery()
    return {
        "created": UserReport.created_at,
        "type": UserReport.type,
        "about": func.coalesce(about, ""),
        "status": case(REPORT_STATUS_RANK, value=UserReport.status, else_=len(REPORT_STATUS_RANK)),
        "assigned": func.coalesce(assignee, ""),
    }


async def reports(session: AsyncSession, params: ReportList) -> AdminPage[Row[Any]]:
    """Rows of (UserReport, sort value, id). Newest first by default (ix_user_reports_status_created_at)."""
    query = select(UserReport)
    if params.status:
        query = query.where(UserReport.status == params.status)
    if params.type:
        query = query.where(UserReport.type == params.type)
    sort = report_sorts()[params.sort]
    return await keyset_page(session, query, sort, UserReport.id, params, params.order == "desc")


async def report(session: AsyncSession, report_id: uuid.UUID, lock: bool = False) -> UserReport | None:
    query = select(UserReport).where(UserReport.id == report_id)
    if lock:
        query = query.with_for_update()
    return await session.scalar(query)


async def is_own_coach_answer(session: AsyncSession, user_id: uuid.UUID, message_id: uuid.UUID) -> bool:
    query = select(CoachMessage.id).where(
        CoachMessage.id == message_id, CoachMessage.user_id == user_id, CoachMessage.role == "assistant"
    )
    return await session.scalar(query) is not None


# --- subscribers ---


async def subscribers(
    session: AsyncSession, params: SubscriberList, sandbox_accounts: list[uuid.UUID] | None
) -> AdminPage[Row[Any]]:
    """Every subscription row of an open account, with its product, the person's name and whether it gives
    access now. A closed account's (deleted, data not erased yet) are left out."""
    access = gives_access_now(sandbox_accounts)
    display_name = func.coalesce(Profile.full_name, User.email)
    query = (
        select(
            Subscription,
            SubscriptionProduct.key.label("product_key"),
            display_name.label("display_name"),
            case((access, True), else_=False).label("access"),
        )
        .join(SubscriptionProduct, SubscriptionProduct.id == Subscription.product_id)
        .join(User, User.id == Subscription.user_id)
        .outerjoin(Profile, Profile.user_id == User.id)
        .where(User.status != "deleted")
    )
    sorts: dict[str, Any] = {
        "user": display_name,
        "product": SubscriptionProduct.key,
        "store": Subscription.store,
        "started": Subscription.started_at,
        # What the Renews column shows: the period's end while it gives access, else nothing.
        "renews": func.coalesce(case((access, Subscription.current_period_end)), NEVER),
        "status": Subscription.status,
    }
    sort = sorts[params.sort]
    return await keyset_page(session, query, sort, Subscription.id, params, params.order == "desc")


# --- list summaries ---


async def users_summary(
    session: AsyncSession, sandbox_accounts: list[uuid.UUID] | None, active_since: datetime
) -> Row[int, int, int, int]:
    """(total, active since `active_since`, premium, suspended) over the Users list's rows (staff too)."""
    query = select(
        func.count(),
        func.count().filter(User.last_active_at >= active_since),
        # IN, not the list's per-row EXISTS: one hashed pass over the subscriptions (22 ms, not 86, at 100k).
        func.count().filter(
            User.id.in_(select(Subscription.user_id).where(gives_access_now(sandbox_accounts)))
        ),
        func.count().filter(User.status == "suspended"),
    ).where(app_users())
    return (await session.execute(query)).one()


async def reports_summary(
    session: AsyncSession, me: uuid.UUID, resolved_since: datetime
) -> Row[int, int, int]:
    """(open, not resolved and assigned to `me`, resolved since `resolved_since`)."""
    query = select(
        func.count().filter(UserReport.status == "open"),
        func.count().filter(UserReport.status != "resolved", UserReport.assigned_to == me),
        func.count().filter(UserReport.status == "resolved", UserReport.resolved_at >= resolved_since),
    )
    return (await session.execute(query)).one()


# --- the top bar's search ---


async def search_users(session: AsyncSession, q: str, limit: int) -> Sequence[Row[uuid.UUID, str, str]]:
    """(id, display name, email): what the Users list shows of a row."""
    display_name = func.coalesce(Profile.full_name, User.email)
    query = (
        select(User.id, display_name, User.email)
        .outerjoin(Profile, Profile.user_id == User.id)
        .where(app_users(), user_matches(q))
        .order_by(display_name, User.id)
        .limit(limit)
    )
    return (await session.execute(query)).all()


# --- the top bar's notifications ---


def notifications(staff_id: uuid.UUID, show_reports: bool, since: datetime) -> Any:
    """Since `since`, newest first: new reports (for staff who see reports) and this staff member's video
    uploads once checked. One row each: (id, kind, at, target_id, name, detail)."""
    exercise_key = MediaUpload.target_ref["exercise"].astext
    videos = (
        select(
            MediaUpload.id,
            case((MediaUpload.status == "ready", "video_ready"), else_="video_rejected").label("kind"),
            MediaUpload.updated_at.label("at"),
            exercise_key.label("target_id"),
            Exercise.name.label("name"),
            MediaUpload.reason.label("detail"),
        )
        .outerjoin(Exercise, Exercise.key == exercise_key)
        .where(
            MediaUpload.user_id == staff_id,
            MediaUpload.purpose == "exercise_video",
            MediaUpload.status.in_(("ready", "rejected")),
            MediaUpload.updated_at >= since,
        )
    )
    if not show_reports:
        return videos.subquery()
    reports = select(
        UserReport.id,
        literal("report_new").label("kind"),
        UserReport.created_at.label("at"),
        cast(UserReport.id, Text).label("target_id"),
        null().label("name"),
        UserReport.type.label("detail"),
    ).where(UserReport.created_at >= since)
    return union_all(reports, videos).subquery()


async def notifications_page(
    session: AsyncSession, found: Any, seen_at: datetime | None, params: AdminListParams
) -> tuple[AdminPage[Row[Any]], int]:
    """A page of `notifications`, and how many of them came after `seen_at` (every one when never seen)."""
    page = await keyset_page(session, select(found), found.c.at, found.c.id, params, descending=True)
    unread = select(func.count()).select_from(found)
    if seen_at is not None:
        unread = unread.where(found.c.at > seen_at)
    return page, (await session.execute(unread)).scalar_one()


async def notifications_seen_at(session: AsyncSession, staff_id: uuid.UUID) -> datetime | None:
    return await session.scalar(select(UserRole.notifications_seen_at).where(UserRole.user_id == staff_id))


async def mark_notifications_seen(session: AsyncSession, staff_id: uuid.UUID) -> None:
    statement = update(UserRole).where(UserRole.user_id == staff_id).values(notifications_seen_at=func.now())
    await session.execute(statement)
