"""Admin reads and writes about people: users, staff names, audit, reports, subscribers and the dashboard
counts. Lists select only the columns they show; anything per row (workout counts, names) is one more query
for the whole page, never one per row."""

import uuid
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

from fastapi_pagination.ext.sqlalchemy import apaginate
from sqlalchemy import ColumnElement, Row, and_, case, exists, func, not_, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import AdminKeysetPage, AdminKeysetParams, CataloguePage, CatalogueParams
from app.models.admin import UserReport
from app.models.auth import AuditLog, Profile, User, UserRole
from app.models.billing import Subscription, SubscriptionProduct
from app.models.coach import CoachMessage
from app.models.workouts import UserWorkout
from app.repositories.subscriptions import gives_access
from app.schemas.admin import UserFilters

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


async def users(
    session: AsyncSession,
    filters: UserFilters,
    params: AdminKeysetParams,
    sandbox_accounts: list[uuid.UUID] | None,
) -> AdminKeysetPage[Row[Any]]:
    """Newest first, keyset on (created_at, id), with the total for these filters."""
    query = user_columns(sandbox_accounts).where(app_users())
    if filters.q and "@" in filters.q:
        query = query.where(User.email == filters.q)  # citext: any case; the unique index
    elif filters.q:
        escaped = filters.q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        query = query.where(Profile.full_name.ilike(f"%{escaped}%"))  # the trigram index
    if filters.status:
        query = query.where(User.status == filters.status)
    if filters.role == "user":
        query = query.where(UserRole.role.is_(None))
    elif filters.role:
        query = query.where(UserRole.role == filters.role)
    if filters.plan:
        is_premium = premium(sandbox_accounts)
        query = query.where(is_premium if filters.plan == "premium" else not_(is_premium))
    query = query.order_by(User.created_at.desc(), User.id.desc())
    page: AdminKeysetPage[Row[Any]] = await apaginate(session, query, params)
    return page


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


async def audit_page(session: AsyncSession, params: AdminKeysetParams) -> AdminKeysetPage[AuditLog]:
    """Newest first, keyset on (created_at, id) (ix_audit_logs_created_at_id)."""
    query = select(AuditLog).order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
    page: AdminKeysetPage[AuditLog] = await apaginate(session, query, params)
    return page


async def recent_audit(session: AsyncSession, limit: int) -> Sequence[AuditLog]:
    query = select(AuditLog).order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(limit)
    return (await session.scalars(query)).all()


async def report_types(session: AsyncSession, report_ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not report_ids:
        return {}
    query = select(UserReport.id, UserReport.type).where(UserReport.id.in_(report_ids))
    return {report_id: kind for report_id, kind in await session.execute(query)}


# --- dashboard ---


async def user_counts(session: AsyncSession, active_since: datetime) -> tuple[int, int]:
    """(app users, of them active since `active_since`), in one pass; staff are not counted."""
    staff_role = exists().where(UserRole.user_id == User.id)
    query = select(func.count(), func.count().filter(User.last_active_at >= active_since)).where(
        app_users(), not_(staff_role)
    )
    row = (await session.execute(query)).one()
    return row[0], row[1]


async def premium_count(session: AsyncSession, sandbox_accounts: list[uuid.UUID] | None) -> int:
    query = select(func.count()).where(app_users(), premium(sandbox_accounts))
    return (await session.execute(query)).scalar_one()


async def workouts_per_day(session: AsyncSession, since: datetime) -> list[tuple[date, int, int]]:
    """(India day, workouts, people who saved one) for workouts started since `since`
    (ix_user_workouts_started_at)."""
    day = func.date(func.timezone(ADMIN_TZ, UserWorkout.started_at)).label("day")
    query = (
        select(day, func.count(), func.count(func.distinct(UserWorkout.user_id)))
        .where(UserWorkout.started_at >= since)
        .group_by(day)
    )
    return [(row[0], row[1], row[2]) for row in await session.execute(query)]


# --- reports ---


async def add_report(session: AsyncSession, report: UserReport) -> None:
    session.add(report)
    await session.flush()


async def reports(
    session: AsyncSession, status: str | None, params: CatalogueParams
) -> CataloguePage[UserReport]:
    """Newest first (ix_user_reports_status_created_at)."""
    query = select(UserReport).order_by(UserReport.created_at.desc(), UserReport.id.desc())
    if status:
        query = query.where(UserReport.status == status)
    page: CataloguePage[UserReport] = await apaginate(session, query, params)
    return page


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
    session: AsyncSession, params: CatalogueParams, sandbox_accounts: list[uuid.UUID] | None
) -> CataloguePage[Row[Any]]:
    """Every subscription row of an open account, newest first, with its product, the person's name and
    whether it gives access now. A closed account's (deleted, data not erased yet) are left out."""
    query = (
        select(
            Subscription,
            SubscriptionProduct.key.label("product_key"),
            func.coalesce(Profile.full_name, User.email).label("display_name"),
            case((gives_access_now(sandbox_accounts), True), else_=False).label("access"),
        )
        .join(SubscriptionProduct, SubscriptionProduct.id == Subscription.product_id)
        .join(User, User.id == Subscription.user_id)
        .outerjoin(Profile, Profile.user_id == User.id)
        .where(User.status != "deleted")
        .order_by(Subscription.started_at.desc(), Subscription.id.desc())
    )
    page: CataloguePage[Row[Any]] = await apaginate(session, query, params)
    return page
