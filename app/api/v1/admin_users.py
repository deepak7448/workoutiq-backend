"""The admin's Users screen (API.md §19 `users.*`)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import AdminPage, AdminPeopleServiceDep, CurrentUser, admin_access
from app.core.pagination import AdminKeysetPage
from app.schemas.admin import AdminUser, StatusChange, UserDelete, UserFilters

router = APIRouter(prefix="/api/v1/admin/users", tags=["admin"])


@router.get("", dependencies=admin_access("users", "view"))
async def list_users(
    people: AdminPeopleServiceDep, filters: Annotated[UserFilters, Query()], page: AdminPage
) -> AdminKeysetPage[AdminUser]:
    """Newest first, with the total for the filters. `q` with an "@" is an exact email, else part of a
    name."""
    return await people.users(filters, page)


@router.get("/{user_id}", dependencies=admin_access("users", "view"))
async def get_user(user_id: uuid.UUID, people: AdminPeopleServiceDep, caller: CurrentUser) -> AdminUser:
    """Opening someone's page is audited (`user.view`)."""
    return await people.view_user(caller, user_id)


@router.patch("/{user_id}/status", dependencies=admin_access("users", "edit"))
async def set_status(
    user_id: uuid.UUID, body: StatusChange, people: AdminPeopleServiceDep, caller: CurrentUser
) -> AdminUser:
    """Suspending signs the person out at once. 409 `self`; a staff account needs an admin (403)."""
    return await people.set_status(caller, user_id, body.status)


@router.delete("/{user_id}", status_code=204, dependencies=admin_access("users", "delete"))
async def delete_user(
    user_id: uuid.UUID, body: UserDelete, people: AdminPeopleServiceDep, caller: CurrentUser
) -> None:
    """The account's email typed again (422 `typed_email`). 409 `self` / `staff`. Closes the account at once,
    emails the person a notice and queues the purge that erases its data within minutes (API.md §16)."""
    await people.delete(caller, user_id, body.typed_email)
