"""Signing staff in on the admin site, and an app user to act on."""

import uuid
from typing import Any

from sqlalchemy import select

from app.models.auth import AuditLog
from tests.conftest import Api
from tests.helpers import sign_up
from tests.integration.test_auth_admin import admin_login, cookie_header, csrf_of, make_staff


async def staff(api: Api, role: str = "admin", email: str | None = None) -> dict[str, str]:
    """Cookie + CSRF headers of a new staff member signed in on the admin site."""
    email = email or f"{role}@example.com"
    await make_staff(api, role, email)
    signed_in = await admin_login(api, email)
    assert signed_in.status_code == 200, signed_in.text
    return cookie_header(signed_in) | {"X-CSRF-Token": csrf_of(signed_in)}


async def app_user(api: Api, email: str = "asha@example.com") -> tuple[uuid.UUID, dict[str, Any]]:
    """A signed-up app user: its id and its `{user, tokens}` body."""
    body = await sign_up(api, email)
    return uuid.UUID(body["user"]["id"]), body


async def audit_actions(api: Api) -> list[tuple[str, str, str]]:
    """(action, target type, target id) of every audit row, oldest first, but the staff accounts' creation."""
    async with api.db() as db:
        rows = await db.execute(
            select(AuditLog.action, AuditLog.target_type, AuditLog.target_id)
            .where(AuditLog.action != "staff.create")
            .order_by(AuditLog.created_at)
        )
        return [(row[0], row[1], row[2]) for row in rows]
