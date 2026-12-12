"""The admin's Users and Reports screens, and `POST /v1/reports` from the app (API.md §18, §19)."""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from arq.connections import ArqRedis
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, field_error
from app.core.messages import ErrorCode, FieldError
from app.core.pagination import AdminKeysetPage, AdminKeysetParams, CataloguePage, CatalogueParams
from app.models.admin import UserReport
from app.models.auth import User
from app.repositories import admin as repo
from app.repositories import admin_content as content
from app.schemas import admin as out
from app.schemas.reports import NewReport
from app.services import audit
from app.services import rate_limit as limits
from app.services.account_deletion import close_account, finish_closing
from app.services.auth import AuthService, Caller
from app.services.meta import MetaService

# Reports from the app: 20 created a day per person, a bound on spam the support team would read.
REPORTS_PER_DAY = 20


def conflict(reason: str, **details: Any) -> AppError:
    """409 with a machine-readable reason the admin shows its own sentence for."""
    return AppError(ErrorCode.CONFLICT, details={"reason": reason, **details})


def admin_user(row: Any, workouts: int) -> out.AdminUser:
    return out.AdminUser(
        id=row.id,
        display_name=row.full_name or row.email,
        email=row.email,
        plan="premium" if row.premium else "free",
        status=row.status,
        role=row.role or "user",
        joined=row.created_at.date(),
        last_active=row.last_active_at.date() if row.last_active_at else None,
        workouts_logged=workouts,
    )


class AdminPeopleService:
    def __init__(self, session: AsyncSession, meta: MetaService, auth: AuthService, queue: ArqRedis) -> None:
        self.session = session
        self.meta = meta
        self.auth = auth
        self.queue = queue

    # --- users ---

    async def users(
        self, filters: out.UserFilters, params: AdminKeysetParams
    ) -> AdminKeysetPage[out.AdminUser]:
        page = await repo.users(self.session, filters, params, await self.meta.sandbox_accounts())
        counts = await repo.workout_counts(self.session, [row.id for row in page.items])
        return AdminKeysetPage(
            items=[admin_user(row, counts.get(row.id, 0)) for row in page.items],
            next_cursor=page.next_cursor,
            total=page.total,
        )

    async def view_user(self, caller: Caller, user_id: uuid.UUID) -> out.AdminUser:
        """One person's page: who opened it is audited (`user.view`, no personal data); lists aren't."""
        found = await self.user(user_id)
        await self.audit(caller, "user.view", "user", str(user_id))
        await self.session.commit()
        return found

    async def user(self, user_id: uuid.UUID) -> out.AdminUser:
        row = await repo.user(self.session, user_id, await self.meta.sandbox_accounts())
        if row is None:
            raise AppError(ErrorCode.NOT_FOUND)
        counts = await repo.workout_counts(self.session, [user_id])
        return admin_user(row, counts.get(user_id, 0))

    async def set_status(self, caller: Caller, user_id: uuid.UUID, status: str) -> out.AdminUser:
        """Suspending ends the person's sign-in at once. Staff accounts: only an admin changes them, and the
        caller is never the target, so an active admin always remains."""
        target = await self.target_user(caller, user_id)
        if target.staff_role is not None and caller.role != "admin":
            raise AppError(ErrorCode.FORBIDDEN)
        target.status = status
        action = "user.suspend" if status == "suspended" else "user.restore"
        await self.audit(caller, action, "user", str(target.id))
        if status == "suspended":
            await self.auth.end_session(target)  # commits
        else:
            await self.session.commit()
        return await self.user(user_id)

    async def delete(self, caller: Caller, user_id: uuid.UUID, typed_email: str) -> None:
        """Closes an app user's account now (sign-in ends, the account leaves every list) and queues the same
        purge as the person's own deletion. Staff accounts are never deleted here."""
        target = await self.target_user(caller, user_id)
        if target.staff_role is not None:
            raise conflict("staff")
        if typed_email.strip().casefold() != target.email.casefold():
            raise field_error("typed_email", FieldError.FIELD_INVALID)
        await close_account(self.session, target)
        await self.audit(caller, "user.delete", "user", str(target.id))
        await finish_closing(self.auth, self.queue, target)

    async def target_user(self, caller: Caller, user_id: uuid.UUID) -> User:
        """The target, locked with the caller. The caller is checked again under the lock: two admins
        suspending each other at once would otherwise both succeed and leave no active admin."""
        if user_id == caller.user.id:
            raise conflict("self")
        locked = await repo.users_for_update(self.session, {caller.user.id, user_id})
        me = locked.get(caller.user.id)
        if me is None or me.status != "active":
            raise AppError(ErrorCode.FORBIDDEN)
        target = locked.get(user_id)
        if target is None:
            raise AppError(ErrorCode.NOT_FOUND)
        return target

    # --- reports ---

    async def create_report(
        self, user_id: uuid.UUID, body: NewReport, report_id: uuid.UUID, redis: Redis
    ) -> None:
        """A content error names a published catalogue item (a draft's key is never confirmed); a coach answer
        one of the person's own coach answers; a bug neither. Only a report that is saved counts towards the
        person's day (a refused one doesn't)."""
        expected = {
            "target_type": body.type == "content_error",
            "target_id": body.type == "content_error",
            "coach_message_id": body.type == "coach_answer",
        }
        for name, needed in expected.items():
            if (getattr(body, name) is not None) != needed:
                raise field_error(name, FieldError.FIELD_REQUIRED if needed else FieldError.FIELD_INVALID)
        if body.target_type and body.target_id:
            slot = content.SLOT_OF[body.target_type]
            if not await content.published_item(self.session, slot, body.target_id):
                raise field_error("target_id", FieldError.FIELD_INVALID)
        if body.coach_message_id and not await repo.is_own_coach_answer(
            self.session, user_id, body.coach_message_id
        ):
            raise field_error("coach_message_id", FieldError.FIELD_INVALID)
        await limits.enforce(redis, f"reports:{user_id}", REPORTS_PER_DAY, limits.DAY_S)
        report = UserReport(id=report_id, reporter_user_id=user_id, **body.model_dump())
        await repo.add_report(self.session, report)
        await self.session.commit()

    async def reports(self, status: str | None, params: CatalogueParams) -> CataloguePage[out.ReportView]:
        page = await repo.reports(self.session, status, params)
        return CataloguePage(
            items=await self.report_views(page.items), next_cursor=page.next_cursor, total=page.total
        )

    async def report(self, report_id: uuid.UUID) -> out.ReportView:
        report = await repo.report(self.session, report_id)
        if report is None:
            raise AppError(ErrorCode.NOT_FOUND)
        return (await self.report_views([report]))[0]

    async def set_report_status(
        self, caller: Caller, report_id: uuid.UUID, status: str, note: str
    ) -> out.ReportView:
        """Resolving needs a note (sent now or saved before); taking it in review assigns it to the caller."""
        report = await self.locked_report(report_id)
        note = note.strip()
        if status == "resolved" and not note and not report.note:
            raise field_error("note", FieldError.FIELD_REQUIRED)
        report.status = status
        report.note = note or report.note
        report.resolved_at = datetime.now(UTC) if status == "resolved" else None
        if status == "in_review" and report.assigned_to is None:
            report.assigned_to = caller.user.id
        action = "report.resolve" if status == "resolved" else "report.status"
        await self.audit(caller, action, "report", str(report.id))
        await self.session.commit()
        return await self.report(report_id)

    async def save_report_note(self, caller: Caller, report_id: uuid.UUID, note: str) -> out.ReportView:
        report = await self.locked_report(report_id)
        report.note = note.strip() or None
        await self.audit(caller, "report.note", "report", str(report.id))
        await self.session.commit()
        return await self.report(report_id)

    async def locked_report(self, report_id: uuid.UUID) -> UserReport:
        report = await repo.report(self.session, report_id, lock=True)
        if report is None:
            raise AppError(ErrorCode.NOT_FOUND)
        return report

    async def report_views(self, reports: Sequence[UserReport]) -> list[out.ReportView]:
        """Names in one query per kind: reporters, staff, then each kind of catalogue item."""
        reporter_ids = {r.reporter_user_id for r in reports if r.reporter_user_id}
        reporters = await repo.names(self.session, reporter_ids)
        assignees = await repo.staff_names(self.session, {r.assigned_to for r in reports if r.assigned_to})
        items: dict[str, dict[str, str]] = {}
        for kind in ("exercise", "food", "program"):
            keys = {r.target_id for r in reports if r.target_type == kind and r.target_id}
            items[kind] = await content.names_by_key(self.session, kind, keys)

        def view(r: UserReport) -> out.ReportView:
            target = None
            about = None
            if r.target_type and r.target_id:
                target = out.ReportTarget(type=r.target_type, id=r.target_id)
                name = items[r.target_type].get(r.target_id)
                about = out.ReportAbout(type=r.target_type, id=r.target_id, name=name) if name else None
            elif r.coach_message_id:
                target = out.ReportTarget(type="coach_message", id=str(r.coach_message_id))
            return out.ReportView(
                id=r.id,
                type=r.type,
                status=r.status,
                created=r.created_at,
                reporter_id=r.reporter_user_id,
                target=target,
                description=r.description,
                note=r.note,
                assigned_to=r.assigned_to,
                platform=r.platform,
                app_version=r.app_version,
                about=about,
                reporter_name=reporters.get(r.reporter_user_id) if r.reporter_user_id else None,
                assignee_name=assignees.get(r.assigned_to) if r.assigned_to else None,
            )

        return [view(r) for r in reports]

    async def audit(self, caller: Caller, action: str, target_type: str, target_id: str) -> None:
        await audit.record(
            self.session,
            actor_user_id=caller.user.id,
            actor_role=caller.role,
            action=action,
            target_type=target_type,
            target_id=target_id,
        )
