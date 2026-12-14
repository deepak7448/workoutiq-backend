"""Admin users, reports, dashboard, audit and subscriptions (API.md §18, §19)."""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from app.models.auth import AuditLog, Profile, User
from app.models.billing import Subscription, SubscriptionProduct
from app.models.coach import CoachConversation, CoachMessage
from tests.admin.helpers import app_user, audit_actions, staff
from tests.admin.test_catalogue import exercise_body
from tests.conftest import Api
from tests.helpers import PASSWORD, bearer, error_code

pytestmark = pytest.mark.integration

USERS = "/api/v1/admin/users"
REPORTS = "/api/v1/admin/reports"
ADMIN_USER_FIELDS = {
    "id",
    "display_name",
    "email",
    "plan",
    "status",
    "role",
    "joined",
    "last_active",
    "workouts_logged",
}


def report_body(**changes: object) -> dict[str, object]:
    body = {"type": "bug", "description": "The timer froze.", "platform": "android", "app_version": "1.4.0"}
    return body | changes


async def send_report(api: Api, headers: dict[str, str], key: str = "k1", **changes: object) -> uuid.UUID:
    response = await api.client.post(
        "/api/v1/reports", json=report_body(**changes), headers=headers | {"Idempotency-Key": key}
    )
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["id"])


# --- users ---


async def test_users_list_shows_no_private_details_and_counts_the_total(api: Api) -> None:
    admin = await staff(api)
    await app_user(api, "asha@example.com")
    await app_user(api, "ravi@example.com")

    response = await api.client.get(USERS, headers=admin, params={"limit": 2})

    assert response.status_code == 200
    page = response.json()
    assert page["total"] == 3  # two app users and the admin
    assert len(page["items"]) == 2
    assert page["next_cursor"]
    assert all(set(item) == ADMIN_USER_FIELDS for item in page["items"])
    rest = await api.client.get(USERS, headers=admin, params={"limit": 2, "cursor": page["next_cursor"]})
    emails = {item["email"] for item in page["items"] + rest.json()["items"]}
    assert emails == {"asha@example.com", "ravi@example.com", "admin@example.com"}


@pytest.mark.parametrize(
    ("params", "emails"),
    [
        ({"q": "ASHA@example.com"}, {"asha@example.com"}),
        ({"role": "user"}, {"asha@example.com", "ravi@example.com"}),
        ({"role": "admin"}, {"admin@example.com"}),
        ({"plan": "premium"}, set()),
        ({"status": "suspended"}, {"ravi@example.com"}),
    ],
)
async def test_users_filters(api: Api, params: dict[str, str], emails: set[str]) -> None:
    admin = await staff(api)
    await app_user(api, "asha@example.com")
    ravi, _ = await app_user(api, "ravi@example.com")
    await api.client.patch(f"{USERS}/{ravi}/status", headers=admin, json={"status": "suspended"})

    response = await api.client.get(USERS, headers=admin, params=params)

    assert {item["email"] for item in response.json()["items"]} == emails
    assert response.json()["total"] == len(emails)


async def test_users_search_by_name(api: Api) -> None:
    admin = await staff(api)  # named "Riya"
    await app_user(api)

    response = await api.client.get(USERS, headers=admin, params={"q": "iy"})

    assert [item["display_name"] for item in response.json()["items"]] == ["Riya"]


async def test_suspending_signs_the_user_out_and_is_audited_once(api: Api) -> None:
    admin = await staff(api)
    user_id, body = await app_user(api)

    response = await api.client.patch(
        f"{USERS}/{user_id}/status", headers=admin, json={"status": "suspended"}
    )

    assert response.status_code == 200
    assert response.json()["status"] == "suspended"
    assert (await api.client.get("/api/v1/me", headers=bearer(body["tokens"]))).status_code in (401, 403)
    assert await audit_actions(api) == [("user.suspend", "user", str(user_id))]
    restored = await api.client.patch(f"{USERS}/{user_id}/status", headers=admin, json={"status": "active"})
    assert restored.json()["status"] == "active"
    assert [row[0] for row in await audit_actions(api)] == ["user.suspend", "user.restore"]


async def test_no_one_suspends_themselves(api: Api) -> None:
    admin = await staff(api)
    me = (await api.client.get("/api/v1/me", headers=admin)).json()["id"]

    response = await api.client.patch(f"{USERS}/{me}/status", headers=admin, json={"status": "suspended"})

    assert response.status_code == 409
    assert response.json()["error"]["details"]["reason"] == "self"
    assert await audit_actions(api) == []


async def test_support_cant_change_a_staff_account(api: Api) -> None:
    await staff(api, "admin")
    support = await staff(api, "support")
    admin_id = (await api.client.get(USERS, headers=support, params={"role": "admin"})).json()["items"][0][
        "id"
    ]

    response = await api.client.patch(
        f"{USERS}/{admin_id}/status", headers=support, json={"status": "suspended"}
    )

    assert response.status_code == 403


async def test_delete_needs_the_typed_email_and_never_takes_staff(api: Api) -> None:
    admin = await staff(api)
    user_id, body = await app_user(api)
    await staff(api, "support")
    support_id = (await api.client.get(USERS, headers=admin, params={"role": "support"})).json()["items"][0][
        "id"
    ]

    wrong = await api.client.request(
        "DELETE", f"{USERS}/{user_id}", headers=admin, json={"typed_email": "someone@example.com"}
    )
    staff_target = await api.client.request(
        "DELETE", f"{USERS}/{support_id}", headers=admin, json={"typed_email": "support@example.com"}
    )
    deleted = await api.client.request(
        "DELETE", f"{USERS}/{user_id}", headers=admin, json={"typed_email": " ASHA@example.com "}
    )

    assert wrong.status_code == 422
    assert "typed_email" in wrong.json()["error"]["fields"]
    assert staff_target.status_code == 409
    assert staff_target.json()["error"]["details"]["reason"] == "staff"
    assert deleted.status_code == 204
    assert (await api.client.get(f"{USERS}/{user_id}", headers=admin)).status_code == 404
    assert (await api.client.get("/api/v1/me", headers=bearer(body["tokens"]))).status_code == 401
    assert await audit_actions(api) == [("user.delete", "user", str(user_id))]


# --- reports ---


async def test_a_report_is_saved_once_per_key(api: Api) -> None:
    _, body = await app_user(api)
    phone = bearer(body["tokens"])

    first = await send_report(api, phone)
    again = await send_report(api, phone)

    assert first == again
    admin = await staff(api, "support")
    page = (await api.client.get(REPORTS, headers=admin)).json()
    assert page["total"] == 1
    assert page["items"][0]["target"] is None
    assert page["items"][0]["reporter_name"] == "Asha"


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"type": "content_error"}, "target_type"),
        ({"type": "content_error", "target_type": "exercise", "target_id": "no_such_exercise"}, "target_id"),
        ({"target_type": "exercise", "target_id": "flat_bench_press"}, "target_type"),
        ({"type": "coach_answer", "coach_message_id": str(uuid.uuid4())}, "coach_message_id"),
    ],
)
async def test_a_report_names_what_it_is_about(
    catalog_api: Api, changes: dict[str, object], field: str
) -> None:
    _, body = await app_user(catalog_api)

    response = await catalog_api.client.post(
        "/api/v1/reports",
        json=report_body(**changes),
        headers=bearer(body["tokens"]) | {"Idempotency-Key": "k1"},
    )

    assert response.status_code == 422
    assert field in response.json()["error"]["fields"]


async def test_reports_about_content_and_coach_answers(catalog_api: Api) -> None:
    api = catalog_api
    user_id, body = await app_user(api)
    phone = bearer(body["tokens"])
    async with api.db() as db:
        chat = CoachConversation(user_id=user_id, title="Chat")
        db.add(chat)
        await db.flush()
        answer = CoachMessage(
            conversation_id=chat.id, user_id=user_id, role="assistant", kind="model", content="…"
        )
        db.add(answer)
        await db.commit()

    await send_report(
        api, phone, "a", type="content_error", target_type="exercise", target_id="flat_bench_press"
    )
    await send_report(api, phone, "b", type="coach_answer", coach_message_id=str(answer.id))

    admin = await staff(api, "support")
    items = (await api.client.get(REPORTS, headers=admin)).json()["items"]
    targets = {item["type"]: item for item in items}
    assert targets["content_error"]["about"]["name"] == "Flat bench press"
    assert targets["coach_answer"]["target"] == {"type": "coach_message", "id": str(answer.id)}


async def test_resolving_needs_a_note_and_review_assigns_the_caller(api: Api) -> None:
    _, body = await app_user(api)
    report_id = await send_report(api, bearer(body["tokens"]))
    support = await staff(api, "support")
    url = f"{REPORTS}/{report_id}"

    no_note = await api.client.patch(f"{url}/status", headers=support, json={"status": "resolved"})
    review = await api.client.patch(f"{url}/status", headers=support, json={"status": "in_review"})
    note = await api.client.put(f"{url}/note", headers=support, json={"note": "Fixed in 1.4.1"})
    resolved = await api.client.patch(f"{url}/status", headers=support, json={"status": "resolved"})

    assert no_note.status_code == 422
    assert "note" in no_note.json()["error"]["fields"]
    assert review.json()["assignee_name"] == "Riya"
    assert note.json()["note"] == "Fixed in 1.4.1"
    assert resolved.json()["status"] == "resolved"
    assert [row[0] for row in await audit_actions(api)] == ["report.status", "report.note", "report.resolve"]


# --- dashboard, audit, lookups, subscriptions ---


async def test_dashboard_counts_real_users_and_shows_recent_audit(api: Api) -> None:
    admin = await staff(api)
    user_id, _ = await app_user(api)
    async with api.db() as db:
        await db.execute(update(User).where(User.id == user_id).values(last_active_at=datetime.now(UTC)))
        await db.commit()
    await api.client.patch(f"{USERS}/{user_id}/status", headers=admin, json={"status": "suspended"})

    response = await api.client.get("/api/v1/admin/dashboard", headers=admin)

    data = response.json()
    assert data["sample"] is False
    kpis = {kpi["id"]: kpi["value"] for kpi in data["kpis"]}
    assert kpis == {"users": 1, "active_this_week": 1, "premium": 0, "workouts_this_week": 0}
    assert [len(series["points"]) for series in data["series"]] == [14, 14]
    assert data["recent"][0]["action"] == "user.suspend"
    assert data["recent"][0]["target_name"] is None  # never a person's name
    assert data["recent"][0]["who_name"] == "Riya"


async def test_audit_is_newest_first_with_a_total(api: Api) -> None:
    admin = await staff(api)
    user_id, _ = await app_user(api)
    for status in ("suspended", "active", "suspended"):
        await api.client.patch(f"{USERS}/{user_id}/status", headers=admin, json={"status": status})

    page = (await api.client.get("/api/v1/admin/audit", headers=admin, params={"limit": 2})).json()

    assert page["total"] == 4  # with the admin account's creation
    assert [row["action"] for row in page["items"]] == ["user.suspend", "user.restore"]


async def test_audit_has_no_write_routes(api: Api) -> None:
    admin = await staff(api)

    for method in ("POST", "PUT", "PATCH", "DELETE"):
        response = await api.client.request(method, "/api/v1/admin/audit", headers=admin)
        assert response.status_code == 405


async def test_lookups_carry_the_upload_limits_and_staff_names(catalog_api: Api) -> None:
    admin = await staff(catalog_api)

    data = (await catalog_api.client.get("/api/v1/admin/lookups", headers=admin)).json()

    assert data["uploadLimits"]["image"] == {
        "types": ["image/jpeg", "image/png", "image/webp"],
        "extensions": [".jpg", ".jpeg", ".png", ".webp"],
        "max_mb": 5,
        "min_px": 600,
    }
    assert data["uploadLimits"]["video"]["max_seconds"] == 60
    assert set(data["uploadLimits"]) == {"image", "video"}
    assert [person["name"] for person in data["people"].values()] == ["Riya"]
    assert data["workoutCategories"]
    assert data["groups"]
    assert data["equipment"]


async def test_subscriptions_are_the_stores_truth(store_api: Api) -> None:
    api = store_api
    support = await staff(api, "support")

    data = (await api.client.get("/api/v1/admin/subscriptions", headers=support)).json()

    assert data["sample"] is False
    assert data["subscribers"] == {"items": [], "next_cursor": None, "total": 0}
    assert {product["key"] for product in data["plans"][0]["products"]} == {"monthly", "yearly"}
    assert all(program["id"] for program in data["premiumPrograms"])


async def test_a_suspended_admin_session_is_refused(api: Api) -> None:
    first = await staff(api, "admin", "first@example.com")
    second = await staff(api, "admin", "second@example.com")
    first_id = (await api.client.get("/api/v1/me", headers=first)).json()["id"]

    await api.client.patch(f"{USERS}/{first_id}/status", headers=second, json={"status": "suspended"})

    response = await api.client.get(USERS, headers=first)
    assert response.status_code in (401, 403)
    assert error_code(response) in ("unauthenticated", "account_suspended", "session_replaced")


# --- review fixes (2026-12-11) ---


async def test_opening_a_users_page_is_audited_and_listing_is_not(api: Api) -> None:
    admin = await staff(api)
    user_id, _ = await app_user(api)

    await api.client.get(USERS, headers=admin, params={"q": "Asha"})
    opened = await api.client.get(f"{USERS}/{user_id}", headers=admin)
    missing = await api.client.get(f"{USERS}/{uuid.uuid4()}", headers=admin)

    assert opened.status_code == 200
    assert missing.status_code == 404
    assert await audit_actions(api) == [("user.view", "user", str(user_id))]
    async with api.db() as db:
        details = await db.scalar(select(AuditLog.details).where(AuditLog.action == "user.view"))
    assert details == {}  # no personal data


async def test_only_admin_and_support_read_the_audit_log(api: Api) -> None:
    admin = await staff(api)
    support = await staff(api, "support")
    editor = await staff(api, "content_editor")
    user_id, _ = await app_user(api)
    await api.client.patch(f"{USERS}/{user_id}/status", headers=admin, json={"status": "suspended"})

    editor_audit = await api.client.get("/api/v1/admin/audit", headers=editor)
    editor_dashboard = (await api.client.get("/api/v1/admin/dashboard", headers=editor)).json()
    support_dashboard = (await api.client.get("/api/v1/admin/dashboard", headers=support)).json()

    assert error_code(editor_audit) == "forbidden"
    assert editor_dashboard["recent"] == []
    assert editor_dashboard["kpis"]
    assert support_dashboard["recent"][0]["action"] == "user.suspend"


async def test_the_audit_log_never_names_an_app_user(api: Api) -> None:
    _, body = await app_user(api, "private.person@example.com")
    changed = await api.client.post(
        "/api/v1/auth/password/change",
        headers=bearer(body["tokens"]),
        json={"current_password": PASSWORD, "new_password": PASSWORD + "-2x"},
    )
    assert changed.status_code == 200, changed.text
    admin = await staff(api)

    rows = (await api.client.get("/api/v1/admin/audit", headers=admin)).json()["items"]
    recent = (await api.client.get("/api/v1/admin/dashboard", headers=admin)).json()["recent"]

    names = {(row["action"], row["who_name"]) for row in rows + recent}
    assert ("password.change", None) in names
    assert all("private" not in (name or "") and "Asha" not in (name or "") for _, name in names)


async def test_staff_without_a_name_are_never_shown_by_email(api: Api) -> None:
    admin = await staff(api)
    support = await staff(api, "support", "nameless@example.com")
    support_id = (await api.client.get("/api/v1/me", headers=support)).json()["id"]
    async with api.db() as db:
        await db.execute(update(Profile).where(Profile.user_id == support_id).values(full_name=None))
        await db.commit()

    people = (await api.client.get("/api/v1/admin/lookups", headers=admin)).json()["people"]

    assert people[support_id] == {"name": None, "role": "support"}


async def test_the_report_limit_counts_saved_reports_per_person(api: Api) -> None:
    _, first_body = await app_user(api, "first@example.com")
    _, second_body = await app_user(api, "second@example.com")
    first, second = bearer(first_body["tokens"]), bearer(second_body["tokens"])
    await send_report(api, first, "same")
    for _ in range(5):  # replays and refused reports don't count
        await send_report(api, first, "same")
        refused = await api.client.post(
            "/api/v1/reports",
            json=report_body(type="content_error"),
            headers=first | {"Idempotency-Key": str(uuid.uuid4())},
        )
        assert refused.status_code == 422
    for n in range(19):
        await send_report(api, first, f"k{n}")

    over = await api.client.post(
        "/api/v1/reports", json=report_body(), headers=first | {"Idempotency-Key": "over"}
    )
    other_person = await api.client.post(
        "/api/v1/reports", json=report_body(), headers=second | {"Idempotency-Key": "k1"}
    )

    assert error_code(over) == "rate_limited"
    assert other_person.status_code == 201  # the same address, another person


async def test_a_draft_is_not_a_report_target(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    await api.client.post("/api/v1/admin/exercises", headers=editor, json=exercise_body())
    _, body = await app_user(api)

    response = await api.client.post(
        "/api/v1/reports",
        json=report_body(type="content_error", target_type="exercise", target_id="cable_fly_low"),
        headers=bearer(body["tokens"]) | {"Idempotency-Key": "k1"},
    )

    assert set(response.json()["error"]["fields"]) == {"target_id"}


async def test_two_admins_suspending_each_other_leave_one_active(api: Api) -> None:
    for round_ in range(5):
        first = await staff(api, "admin", f"first{round_}@example.com")
        second = await staff(api, "admin", f"second{round_}@example.com")
        first_id = (await api.client.get("/api/v1/me", headers=first)).json()["id"]
        second_id = (await api.client.get("/api/v1/me", headers=second)).json()["id"]

        responses = await asyncio.gather(
            api.client.patch(f"{USERS}/{second_id}/status", headers=first, json={"status": "suspended"}),
            api.client.patch(f"{USERS}/{first_id}/status", headers=second, json={"status": "suspended"}),
        )

        assert sorted(r.status_code for r in responses) == [200, 403], [r.text for r in responses]


async def test_a_closed_account_has_no_name_in_reports_or_subscribers(store_api: Api) -> None:
    api = store_api
    admin = await staff(api)
    user_id, body = await app_user(api)
    await send_report(api, bearer(body["tokens"]))
    async with api.db() as db:
        product = await db.scalar(select(SubscriptionProduct.id).limit(1))
        now = datetime.now(UTC)
        db.add(
            Subscription(
                user_id=user_id,
                store="google_play",
                product_id=product,
                status="active",
                original_transaction_ref="GPA.test-only",
                started_at=now,
                current_period_end=now + timedelta(days=30),
                auto_renews=True,
                environment="production",
                last_verified_at=now,
            )
        )
        await db.commit()
    listed = (await api.client.get("/api/v1/admin/subscriptions", headers=admin)).json()["subscribers"]
    assert listed["total"] == 1

    await api.client.request(
        "DELETE", f"{USERS}/{user_id}", headers=admin, json={"typed_email": "asha@example.com"}
    )

    report = (await api.client.get(REPORTS, headers=admin)).json()["items"][0]
    subscribers = (await api.client.get("/api/v1/admin/subscriptions", headers=admin)).json()["subscribers"]
    assert report["reporter_name"] is None
    assert subscribers == {"items": [], "next_cursor": None, "total": 0}
