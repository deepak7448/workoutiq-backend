"""The admin's user page (API.md §19, 2026-12-25): training counts and the recent account events, changing a
staff role, and sending the forgot-password email for someone."""

import asyncio
import uuid
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select, update

from app.models.auth import AuditLog, User
from app.models.programs import WorkoutPlanRoutine
from app.models.workouts import UserWorkout
from app.services import otp
from app.services.admin import people
from tests.admin.helpers import app_user, audit_actions, staff
from tests.admin.test_people import USERS
from tests.conftest import Api
from tests.helpers import PASSWORD, bearer, error_code, login

pytestmark = pytest.mark.integration

INDIA = ZoneInfo("Asia/Kolkata")


def india_noon(day: date) -> datetime:
    return datetime.combine(day, time(12), INDIA)


async def add_workouts(api: Api, user_id: uuid.UUID, *workouts: tuple[datetime, int, str | None]) -> None:
    """(started, seconds, routine key) each."""
    async with api.db() as db:
        db.add_all(
            UserWorkout(
                user_id=user_id,
                client_uuid=uuid.uuid4(),
                name="Upper A",
                routine_ref=routine,
                started_at=started,
                tz_offset_min=330,
                duration_s=seconds,
            )
            for started, seconds, routine in workouts
        )
        await db.commit()


async def activity(api: Api, headers: dict[str, str], user_id: object, **params: Any) -> dict[str, Any]:
    response = await api.client.get(f"{USERS}/{user_id}/activity", headers=headers, params=params)
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()
    return data


def sign_in_times(data: dict[str, Any]) -> list[str]:
    return [event["when"] for event in data["recent"] if event["action"] == "sign_in"]


# --- activity ---


async def test_activity_is_counts_only_over_the_range(catalog_api: Api) -> None:
    api = catalog_api
    admin = await staff(api)
    user_id, _ = await app_user(api)
    other_id, _ = await app_user(api, "other@example.com")
    async with api.db() as db:
        # One routine of each of two programs.
        query = select(func.min(WorkoutPlanRoutine.key)).group_by(WorkoutPlanRoutine.plan_id).limit(2)
        first_program, second_program = (await db.scalars(query)).all()
    today = datetime.now(INDIA).date()
    await add_workouts(
        api,
        user_id,
        (india_noon(today), 1800, first_program),
        (india_noon(today), 1800, None),  # a free workout: no program
        (india_noon(today - timedelta(days=3)), 600, "phone_only_routine"),  # a custom routine
        (india_noon(today - timedelta(days=20)), 900, second_program),  # before the range
    )
    await add_workouts(api, other_id, (india_noon(today), 3600, first_program))

    data = await activity(api, admin, user_id)

    assert set(data) == {"range", "totals", "points", "recent"}
    assert data["range"] == {"days": 14, "start": str(today - timedelta(days=13)), "end": str(today)}
    # Programs are counted over all time; the rest over the range.
    assert data["totals"] == {"workouts": 3, "plans_followed": 2, "active_days": 2, "minutes": 70}
    assert len(data["points"]) == 14
    assert data["points"][-1] == {"date": str(today), "value": 2}
    assert data["points"][-4] == {"date": str(today - timedelta(days=3)), "value": 1}
    assert sum(point["value"] for point in data["points"]) == 3
    week = await activity(api, admin, user_id, days=7)
    assert len(week["points"]) == 7


async def test_activity_days_are_india_days(api: Api) -> None:
    admin = await staff(api)
    user_id, _ = await app_user(api)
    today = datetime.now(INDIA).date()
    first = today - timedelta(days=6)
    await add_workouts(
        api,
        user_id,
        (datetime.combine(first, time(), INDIA) - timedelta(minutes=1), 600, None),  # the day before: out
        (datetime.combine(first, time(), INDIA), 600, None),
        (datetime.combine(first, time(23, 59), INDIA), 600, None),
        (datetime.combine(today, time(), INDIA), 600, None),
        (datetime.combine(today, time(23, 59), INDIA), 600, None),
    )

    data = await activity(api, admin, user_id, days=7)

    assert [point["value"] for point in data["points"]] == [2, 0, 0, 0, 0, 0, 2]
    assert data["totals"]["workouts"] == 4


async def test_activity_refuses_unknown_people_and_ranges(api: Api) -> None:
    admin = await staff(api)
    user_id, _ = await app_user(api)

    missing = await api.client.get(f"{USERS}/{uuid.uuid4()}/activity", headers=admin)
    odd_range = await api.client.get(f"{USERS}/{user_id}/activity", headers=admin, params={"days": 10})
    quarter = await api.client.get(f"{USERS}/{user_id}/activity", headers=admin, params={"days": 90})

    assert missing.status_code == 404
    assert odd_range.status_code == quarter.status_code == 422  # a month at most for one person
    assert (await activity(api, admin, user_id))["totals"] == {
        "workouts": 0,
        "plans_followed": 0,
        "active_days": 0,
        "minutes": 0,
    }


async def test_recent_activity_lists_account_events_newest_first(api: Api) -> None:
    admin = await staff(api)
    user_id, _ = await app_user(api)
    await api.client.patch(f"{USERS}/{user_id}/status", headers=admin, json={"status": "suspended"})
    await api.client.patch(f"{USERS}/{user_id}/status", headers=admin, json={"status": "active"})
    await api.client.get(f"{USERS}/{user_id}", headers=admin)  # a page opening is not an event
    signed_in = await login(api.client, "asha@example.com")
    assert signed_in.status_code == 200
    await api.client.patch(f"{USERS}/{user_id}/role", headers=admin, json={"role": "support"})

    recent = (await activity(api, admin, user_id))["recent"]

    assert [(event["action"], event["by"], event["who_name"]) for event in recent] == [
        ("user.role", "staff", "Riya"),
        ("sign_in", "self", None),
        ("user.restore", "staff", "Riya"),
        ("user.suspend", "staff", "Riya"),
    ]
    assert set(recent[0]) == {"action", "when", "by", "who_name"}


async def test_recent_activity_shows_the_persons_own_changes_unnamed(api: Api) -> None:
    admin = await staff(api)
    user_id, body = await app_user(api)
    signed_in = [
        e["when"] for e in (await activity(api, admin, user_id))["recent"] if e["action"] == "sign_in"
    ]
    changed = await api.client.post(
        "/api/v1/auth/password/change",
        headers=bearer(body["tokens"]),
        json={"current_password": PASSWORD, "new_password": "another-long-passphrase"},
    )
    assert changed.status_code == 200, changed.text

    recent = (await activity(api, admin, user_id))["recent"]

    assert ("password.change", "self", None) in [(e["action"], e["by"], e["who_name"]) for e in recent]
    # A password change continues the sign-in: it doesn't start a new one.
    assert sign_in_times({"recent": recent}) == signed_in


# --- role ---


async def test_an_admin_changes_a_role_and_it_is_audited(api: Api) -> None:
    admin = await staff(api)
    user_id, body = await app_user(api)

    promoted = await api.client.patch(f"{USERS}/{user_id}/role", headers=admin, json={"role": "support"})
    again = await api.client.patch(f"{USERS}/{user_id}/role", headers=admin, json={"role": "support"})

    assert promoted.status_code == 200
    assert promoted.json()["role"] == "support"
    assert again.json()["role"] == "support"
    # Promoting a plain user keeps their phone sign-in.
    assert (await api.client.get("/api/v1/me", headers=bearer(body["tokens"]))).status_code == 200
    assert await audit_actions(api) == [("user.role", "user", str(user_id))]  # the repeat changes nothing
    async with api.db() as db:
        details = await db.scalar(select(AuditLog.details).where(AuditLog.action == "user.role"))
    assert details == {"from": "user", "to": "support"}


async def test_a_staff_member_whose_role_goes_is_signed_out(api: Api) -> None:
    admin = await staff(api, "admin", "first@example.com")
    support = await staff(api, "support")
    support_id = (await api.client.get("/api/v1/me", headers=support)).json()["id"]

    demoted = await api.client.patch(f"{USERS}/{support_id}/role", headers=admin, json={"role": "user"})

    assert demoted.status_code == 200
    assert demoted.json()["role"] == "user"
    assert (await api.client.get(USERS, headers=support)).status_code == 401


async def test_a_staff_role_change_ends_the_old_sign_in(api: Api) -> None:
    admin = await staff(api, "admin", "first@example.com")
    support = await staff(api, "support")
    support_id = (await api.client.get("/api/v1/me", headers=support)).json()["id"]

    changed = await api.client.patch(
        f"{USERS}/{support_id}/role", headers=admin, json={"role": "content_editor"}
    )

    assert changed.json()["role"] == "content_editor"
    assert (await api.client.get("/api/v1/me", headers=support)).status_code == 401


async def test_only_an_admin_changes_roles_and_never_their_own(api: Api) -> None:
    admin = await staff(api)
    support = await staff(api, "support")
    me = (await api.client.get("/api/v1/me", headers=admin)).json()["id"]
    user_id, _ = await app_user(api)

    by_support = await api.client.patch(f"{USERS}/{user_id}/role", headers=support, json={"role": "admin"})
    own = await api.client.patch(f"{USERS}/{me}/role", headers=admin, json={"role": "support"})
    unknown_role = await api.client.patch(f"{USERS}/{user_id}/role", headers=admin, json={"role": "owner"})
    missing = await api.client.patch(f"{USERS}/{uuid.uuid4()}/role", headers=admin, json={"role": "support"})

    assert by_support.status_code == 403
    assert own.status_code == 409
    assert own.json()["error"]["details"]["reason"] == "self"
    assert unknown_role.status_code == 422
    assert missing.status_code == 404
    assert await audit_actions(api) == []


async def test_two_admins_demoting_each_other_leave_one_admin(api: Api) -> None:
    for round_ in range(5):
        first = await staff(api, "admin", f"first{round_}@example.com")
        second = await staff(api, "admin", f"second{round_}@example.com")
        first_id = (await api.client.get("/api/v1/me", headers=first)).json()["id"]
        second_id = (await api.client.get("/api/v1/me", headers=second)).json()["id"]

        responses = await asyncio.gather(
            api.client.patch(f"{USERS}/{second_id}/role", headers=first, json={"role": "support"}),
            api.client.patch(f"{USERS}/{first_id}/role", headers=second, json={"role": "support"}),
        )

        assert sorted(r.status_code for r in responses) == [200, 403], [r.text for r in responses]


async def test_an_admin_demoted_mid_request_cant_suspend_the_other(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B's request passed authentication as an admin, then A demotes B before B's suspension of A runs:
    B's role is read again under the lock, so A stays the active admin."""
    first = await staff(api, "admin", "first@example.com")
    second = await staff(api, "admin", "second@example.com")
    first_id = (await api.client.get("/api/v1/me", headers=first)).json()["id"]
    second_id = (await api.client.get("/api/v1/me", headers=second)).json()["id"]
    demoted = asyncio.Event()
    target_user = people.AdminPeopleService.target_user

    async def after_demotion(self: Any, caller: Any, user_id: uuid.UUID, action: str) -> Any:
        if str(caller.user.id) == second_id:
            await demoted.wait()
        return await target_user(self, caller, user_id, action)

    monkeypatch.setattr(people.AdminPeopleService, "target_user", after_demotion)
    suspending = asyncio.create_task(
        api.client.patch(f"{USERS}/{first_id}/status", headers=second, json={"status": "suspended"})
    )
    await asyncio.sleep(0.2)  # B's request is past authentication and waits
    demote = await api.client.patch(f"{USERS}/{second_id}/role", headers=first, json={"role": "support"})
    demoted.set()
    suspend = await suspending

    assert demote.status_code == 200
    assert suspend.status_code == 403
    async with api.db() as db:
        status = await db.scalar(select(User.status).where(User.id == uuid.UUID(first_id)))
    assert status == "active"


# --- password reset ---


async def test_a_reset_email_goes_to_the_person_only(api: Api) -> None:
    admin = await staff(api)
    user_id, _ = await app_user(api)

    sent = await api.client.post(f"{USERS}/{user_id}/password-reset", headers=admin)
    again = await api.client.post(f"{USERS}/{user_id}/password-reset", headers=admin)

    assert sent.status_code == 202
    assert sent.json() is None  # nothing of the code reaches the admin
    assert again.status_code == 429  # the forgot-password resend wait
    code = api.outbox.last_code("asha@example.com", "reset_password")
    reset = await api.client.post(
        "/api/v1/auth/password/reset",
        json={"email": "asha@example.com", "code": code, "new_password": "another-long-passphrase"},
    )
    assert reset.status_code == 204
    assert await audit_actions(api) == [
        ("user.password_reset", "user", str(user_id)),
        ("password.reset", "user", str(user_id)),
    ]


async def test_no_reset_for_accounts_without_a_password_or_suspended(api: Api) -> None:
    admin = await staff(api)
    google_id, _ = await app_user(api, "google@example.com")
    suspended_id, _ = await app_user(api)
    async with api.db() as db:
        await db.execute(update(User).where(User.id == google_id).values(password_hash=None))
        await db.execute(update(User).where(User.id == suspended_id).values(status="suspended"))
        await db.commit()

    no_password = await api.client.post(f"{USERS}/{google_id}/password-reset", headers=admin)
    suspended = await api.client.post(f"{USERS}/{suspended_id}/password-reset", headers=admin)

    assert no_password.status_code == suspended.status_code == 409
    assert no_password.json()["error"]["details"]["reason"] == "no_password"
    assert suspended.json()["error"]["details"]["reason"] == "suspended"
    assert [m for m in api.outbox.sent if m.template == "reset_password"] == []


async def test_no_reset_for_your_own_account(api: Api) -> None:
    admin = await staff(api)
    me = (await api.client.get("/api/v1/me", headers=admin)).json()["id"]

    own = await api.client.post(f"{USERS}/{me}/password-reset", headers=admin)

    assert own.status_code == 409
    assert own.json()["error"]["details"]["reason"] == "self"


async def test_staff_resets_skip_the_per_ip_limit(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every staff request comes from the admin server's one address: only the per-email limits apply."""
    admin = await staff(api)
    user_id, _ = await app_user(api)
    monkeypatch.setattr(otp, "SENDS_PER_IP_PER_HOUR", 0)

    forgot = await api.client.post("/api/v1/auth/password/forgot", json={"email": "other@example.com"})
    sent = await api.client.post(f"{USERS}/{user_id}/password-reset", headers=admin)

    assert forgot.status_code == 429  # the per-IP limit is on for everyone else
    assert sent.status_code == 202


async def test_support_resets_app_users_but_not_staff(api: Api) -> None:
    admin = await staff(api)
    support = await staff(api, "support")
    admin_id = (await api.client.get("/api/v1/me", headers=admin)).json()["id"]
    user_id, _ = await app_user(api)

    for_user = await api.client.post(f"{USERS}/{user_id}/password-reset", headers=support)
    for_admin = await api.client.post(f"{USERS}/{admin_id}/password-reset", headers=support)

    assert for_user.status_code == 202
    assert for_admin.status_code == 403
    assert error_code(for_admin) == "forbidden"
