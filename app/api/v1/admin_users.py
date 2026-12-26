"""The admin's Users screen (API.md §19 `users.*`)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import AdminPeopleServiceDep, CurrentUser, admin_access
from app.core.pagination import AdminPage
from app.schemas.admin import (
    ActivityDays,
    AdminUser,
    RoleChange,
    StatusChange,
    UserActivity,
    UserDelete,
    UserList,
    UsersSummary,
)

router = APIRouter(prefix="/api/v1/admin/users", tags=["admin"])


@router.get("", dependencies=admin_access("users", "view"))
async def list_users(
    people: AdminPeopleServiceDep, query: Annotated[UserList, Query()]
) -> AdminPage[AdminUser]:
    """Newest first unless sorted, with the total for the filters. `q` with an "@" is an exact email, else
    part of a name."""
    return await people.users(query)


@router.get("/summary", dependencies=admin_access("users", "view"))  # before `/{user_id}`
async def users_summary(people: AdminPeopleServiceDep) -> UsersSummary:
    """Counts over the list's rows (staff too): all, active in the last 7 days, Premium, suspended."""
    return await people.users_summary()


@router.get("/{user_id}", dependencies=admin_access("users", "view"))
async def get_user(user_id: uuid.UUID, people: AdminPeopleServiceDep, caller: CurrentUser) -> AdminUser:
    """Opening someone's page is audited (`user.view`)."""
    return await people.view_user(caller, user_id)


@router.get("/{user_id}/activity", dependencies=admin_access("users", "view"))
async def user_activity(
    user_id: uuid.UUID, people: AdminPeopleServiceDep, days: ActivityDays = 14
) -> UserActivity:
    """Training totals and workouts per day over the last `days` (7, 14 or 30), and the latest events on
    the account. Counts only: no workout, exercise, weight or health detail."""
    return await people.activity(user_id, days)


@router.patch("/{user_id}/status", dependencies=admin_access("users", "edit"))
async def set_status(
    user_id: uuid.UUID, body: StatusChange, people: AdminPeopleServiceDep, caller: CurrentUser
) -> AdminUser:
    """Suspending signs the person out at once. 409 `self`; a staff account needs an admin (403)."""
    return await people.set_status(caller, user_id, body.status)


@router.patch("/{user_id}/role", dependencies=admin_access("users", "edit"))
async def set_role(
    user_id: uuid.UUID, body: RoleChange, people: AdminPeopleServiceDep, caller: CurrentUser
) -> AdminUser:
    """Admin only (403). 409 `self`. A staff member whose role changes or goes is signed out."""
    return await people.set_role(caller, user_id, body.role)


@router.post("/{user_id}/password-reset", status_code=202, dependencies=admin_access("users", "edit"))
async def send_password_reset(user_id: uuid.UUID, people: AdminPeopleServiceDep, caller: CurrentUser) -> None:
    """Emails the person the forgot-password code. 409 `self` / `suspended` / `no_password`; a staff account
    needs an admin (403); 429 within the forgot-password per-email send limits."""
    await people.send_password_reset(caller, user_id)


@router.delete("/{user_id}", status_code=204, dependencies=admin_access("users", "delete"))
async def delete_user(
    user_id: uuid.UUID, body: UserDelete, people: AdminPeopleServiceDep, caller: CurrentUser
) -> None:
    """The account's email typed again (422 `typed_email`). 409 `self` / `staff`. Closes the account at once,
    emails the person a notice and queues the purge that erases its data within minutes (API.md §16)."""
    await people.delete(caller, user_id, body.typed_email)
