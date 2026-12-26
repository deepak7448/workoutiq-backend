"""The admin's Users and Reports screens, and `POST /v1/reports` from the app (API.md §18, §19)."""

import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

from arq.connections import ArqRedis
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, field_error
from app.core.messages import ErrorCode, FieldError
from app.core.pagination import AdminPage
from app.core.permissions import Matrix, Role, can
from app.models.admin import UserReport
from app.models.auth import User
from app.repositories import admin as repo
from app.repositories import admin_content as content
from app.schemas import admin as out
from app.schemas.reports import NewReport
from app.services import audit
from app.services import rate_limit as limits
from app.services.account_deletion import close_account, finish_closing
from app.services.admin.overview import daily_points, instants, last_days
from app.services.auth import AuthService, Caller
from app.services.meta import MetaService

# Reports from the app: 20 created a day per person, a bound on spam the support team would read.
REPORTS_PER_DAY = 20
# The user page's Recent activity list: its length in the admin's mockup (protocol with the admin).
RECENT_EVENTS = 10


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


def actor_kind(actor_id: uuid.UUID | None, user_id: uuid.UUID) -> Literal["staff", "self", "system"]:
    """Who did something to an account: the system (no actor), the person, or a staff member."""
    if actor_id is None:
        return "system"
    if actor_id == user_id:
        return "self"
    return "staff"


class AdminPeopleService:
    def __init__(
        self, session: AsyncSession, meta: MetaService, auth: AuthService, queue: ArqRedis, rbac: Matrix
    ) -> None:
        self.session = session
        self.meta = meta
        self.auth = auth
        self.queue = queue
        self.rbac = rbac

    # --- users ---

    async def users(self, params: out.UserList) -> AdminPage[out.AdminUser]:
        page = await repo.users(self.session, params, await self.meta.sandbox_accounts())
        counts = await repo.workout_counts(self.session, [row.id for row in page.items])
        return page.with_items([admin_user(row, counts.get(row.id, 0)) for row in page.items])

    async def users_summary(self) -> out.UsersSummary:
        week_ago = datetime.now(UTC) - timedelta(days=7)
        row = await repo.users_summary(self.session, await self.meta.sandbox_accounts(), week_ago)
        total, active_7d, premium, suspended = row
        return out.UsersSummary(total=total, active_7d=active_7d, premium=premium, suspended=suspended)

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

    async def activity(self, user_id: uuid.UUID, days: out.ActivityDays) -> out.UserActivity:
        """The person's training as counts over the last `days` India days (today included), as on the
        dashboard, and the latest events on the account. Nothing they logged is shown (user 2026-12-25)."""
        if await repo.user(self.session, user_id, await self.meta.sandbox_accounts()) is None:
            raise AppError(ErrorCode.NOT_FOUND)
        shown = last_days(days)
        since, until = instants(shown)
        workouts_on: dict[date, int] = {}
        seconds = 0
        for day, count, day_seconds in await repo.workouts_by_day(self.session, user_id, since, until):
            workouts_on[day] = count
            seconds += day_seconds
        return out.UserActivity(
            range=shown,
            totals=out.TrainingTotals(
                workouts=sum(workouts_on.values()),
                plans_followed=await repo.programs_followed(self.session, user_id),
                active_days=len(workouts_on),
                minutes=round(seconds / 60),
            ),
            points=daily_points(shown, workouts_on),
            recent=await self.account_events(user_id),
        )

    async def account_events(self, user_id: uuid.UUID) -> list[out.UserEvent]:
        """The newest audit entries about the account and its current sign-in, newest first. Only staff are
        named (as in the audit log)."""
        entries = await repo.account_events(self.session, user_id, RECENT_EVENTS)
        staff_ids = {e.actor_user_id for e in entries if e.actor_user_id and e.actor_user_id != user_id}
        names = await repo.staff_names(self.session, staff_ids)
        events = [
            out.UserEvent(
                action=e.action,
                when=e.created_at,
                by=actor_kind(e.actor_user_id, user_id),
                who_name=names.get(e.actor_user_id) if e.actor_user_id else None,
            )
            for e in entries
        ]
        signed_in = await repo.last_sign_in(self.session, user_id)
        if signed_in is not None:
            events.append(out.UserEvent(action="sign_in", when=signed_in, by="self", who_name=None))
        events.sort(key=lambda event: event.when, reverse=True)
        return events[:RECENT_EVENTS]

    async def set_status(self, caller: Caller, user_id: uuid.UUID, status: str) -> out.AdminUser:
        """Suspending ends the person's sign-in at once. Staff accounts: only an admin changes them, and the
        caller is never the target, so an active admin always remains."""
        target, my_role, target_role = await self.target_user(caller, user_id, "edit")
        if target_role != "user" and my_role != "admin":
            raise AppError(ErrorCode.FORBIDDEN)
        target.status = status
        action = "user.suspend" if status == "suspended" else "user.restore"
        await self.audit(caller, action, "user", str(target.id))
        if status == "suspended":
            await self.auth.end_session(target)  # commits
        else:
            await self.session.commit()
        return await self.user(user_id)

    async def set_role(self, caller: Caller, user_id: uuid.UUID, role: Role) -> out.AdminUser:
        """Admin only, never on themselves, so an active admin always remains. A staff member whose role
        changes or goes is signed out, as on suspension, so no open admin tab keeps the old role's screens
        (every request re-reads the role, so the old powers end at once either way)."""
        target, my_role, old = await self.target_user(caller, user_id, "edit")
        if my_role != "admin":
            raise AppError(ErrorCode.FORBIDDEN)
        if role == old:
            return await self.user(user_id)
        await repo.set_role(self.session, target.id, role, caller.user.id)
        await self.audit(caller, "user.role", "user", str(target.id), {"from": old, "to": role})
        if old != "user":
            await self.auth.end_session(target)  # commits
        else:
            await self.session.commit()
        return await self.user(user_id)

    async def send_password_reset(self, caller: Caller, user_id: uuid.UUID) -> None:
        """The forgot-password email (a code the person types in the app), sent for them, within its per-email
        limits; not its per-IP one, since every staff request comes from the admin server's one address. The
        code goes only to the person's email, never to the admin."""
        target, my_role, target_role = await self.target_user(caller, user_id, "edit")
        if target_role != "user" and my_role != "admin":
            raise AppError(ErrorCode.FORBIDDEN)
        if target.status != "active":
            raise conflict("suspended")  # a suspended account can't reset its password
        if target.password_hash is None:
            raise conflict("no_password")  # Google / Apple sign-in only
        await self.auth.otp.check_email_limits(target.email, "reset_password")
        await self.audit(caller, "user.password_reset", "user", str(target.id))
        await self.auth.otp.send(target, "reset_password")  # commits the audit row with the code

    async def delete(self, caller: Caller, user_id: uuid.UUID, typed_email: str) -> None:
        """Closes an app user's account now (sign-in ends, the account leaves every list) and queues the same
        purge as the person's own deletion. Staff accounts are never deleted here."""
        target, _, target_role = await self.target_user(caller, user_id, "delete")
        if target_role != "user":
            raise conflict("staff")
        if typed_email.strip().casefold() != target.email.casefold():
            raise field_error("typed_email", FieldError.FIELD_INVALID)
        await close_account(self.session, target)
        await self.audit(caller, "user.delete", "user", str(target.id))
        await finish_closing(self.auth, self.queue, target)

    async def target_user(self, caller: Caller, user_id: uuid.UUID, action: str) -> tuple[User, str, str]:
        """The target locked with the caller, the caller's role and the target's. Both roles are read after
        the lock, and the caller must still be active and allowed `users.<action>`: the request's role was
        read before the wait, so an admin demoted or suspended meanwhile would otherwise still act, and two
        admins acting on each other at once could leave no active admin."""
        if user_id == caller.user.id:
            raise conflict("self")
        locked = await repo.users_for_update(self.session, {caller.user.id, user_id})
        me = locked.get(caller.user.id)
        if me is None or me.status != "active":
            raise AppError(ErrorCode.FORBIDDEN)
        target = locked.get(user_id)
        if target is None:
            raise AppError(ErrorCode.NOT_FOUND)
        # A new query: the locking one's snapshot predates the wait, and a role change doesn't touch `users`.
        roles = await repo.staff_roles(self.session, {me.id, target.id})
        my_role = roles.get(me.id, "user")
        if not can(self.rbac, my_role, "users", action):
            raise AppError(ErrorCode.FORBIDDEN)
        return target, my_role, roles.get(target.id, "user")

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

    async def reports(self, params: out.ReportList) -> AdminPage[out.ReportView]:
        page = await repo.reports(self.session, params)
        return page.with_items(await self.report_views([row.UserReport for row in page.items]))

    async def reports_summary(self, caller: Caller) -> out.ReportsSummary:
        week_ago = datetime.now(UTC) - timedelta(days=7)
        opened, mine, resolved = await repo.reports_summary(self.session, caller.user.id, week_ago)
        return out.ReportsSummary(open=opened, assigned_to_me=mine, resolved_7d=resolved)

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

    async def audit(
        self,
        caller: Caller,
        action: str,
        target_type: str,
        target_id: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        await audit.record(
            self.session,
            actor_user_id=caller.user.id,
            actor_role=caller.role,
            action=action,
            target_type=target_type,
            target_id=target_id,
            details=details,
        )
