"""Account deletion (API.md §16, ARCHITECTURE §18): `DELETE /v1/me` and the admin's `users.delete` close the
account at once, and `purge_account` leaves no row or file holding the person's id."""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Column, func, select, text, update

from app.core.redis_keys import delete_matching
from app.db.base import Base
from app.models.admin import UserReport
from app.models.auth import AuditLog, User
from app.models.billing import Subscription, SubscriptionProduct
from app.models.catalogue import Exercise
from app.models.coach import CoachMessage
from app.models.configuration import ConfigKey, Configuration
from app.models.privacy import DataExport, DeletionLog
from app.services.export import ExportService
from app.services.meta import MetaService
from app.worker.jobs.purge import purge_account
from tests.admin.helpers import app_user, staff
from tests.conftest import Api
from tests.fakes import MemoryStorage
from tests.helpers import PASSWORD, bearer, coach_chat, error_code, login, save_config, sign_up, signed_in
from tests.integration.test_auth_admin import make_staff
from tests.integration.test_export import ask, build, log_everything
from tests.integration.test_meta import CONTACT
from tests.integration.test_uploads import start

pytestmark = pytest.mark.integration

ME = "/api/v1/me"
CONVERSATIONS = "/api/v1/ai-coach/conversations"
# Columns that hold a user id without a foreign key: erased by the purge, or kept on purpose.
ERASED_WITHOUT_FK = {"configuration.updated_by"}
KEPT_ON_PURPOSE = {
    "audit_logs.actor_user_id",  # who did what stays provable; a bare id, no personal data (ARCHITECTURE §18)
    "deletion_log.user_id",  # re-applied after a restore (docs/runbooks/restore.md)
}


def user_id_columns() -> set[Column[Any]]:
    """Every column that can hold a user id, found from the models: a foreign key to `users.id`, or a uuid
    named like one. A new column without a foreign key must be added to one of the two lists above."""
    found = set()
    for table in Base.metadata.sorted_tables:
        for column in table.columns:
            name = f"{table.name}.{column.name}"
            if any(fk.column.table.name == "users" for fk in column.foreign_keys):
                found.add(column)
            elif column.type.python_type is uuid.UUID and column.name.endswith(("user_id", "_by")):
                assert name in ERASED_WITHOUT_FK | KEPT_ON_PURPOSE, name
                if name in ERASED_WITHOUT_FK:
                    found.add(column)
    return found


async def rows_holding(api: Api, user_id: uuid.UUID) -> dict[str, int]:
    async with api.db() as session:
        counts = {}
        for column in user_id_columns():
            count = await session.scalar(
                select(func.count()).select_from(column.table).where(column == user_id)
            )
            if count:
                counts[f"{column.table.name}.{column.name}"] = count
        return counts


async def run_purge(api: Api, user_id: uuid.UUID) -> None:
    ctx = {"sessionmaker": api.app.state.sessionmaker, "storage": api.storage, "redis": api.app.state.redis}
    await purge_account(ctx, str(user_id))


async def delete_me(api: Api, headers: dict[str, str], **body: Any) -> Any:
    return await api.client.request(
        "DELETE", ME, headers=headers, json={"password": PASSWORD, "confirm": "DELETE"} | body
    )


async def test_deleting_the_account_closes_it_now_and_the_purge_leaves_nothing(catalog_api: Api) -> None:
    api = catalog_api
    signed_up = await sign_up(api, "asha@example.com")
    asha, asha_id = bearer(signed_up["tokens"]), uuid.UUID(signed_up["user"]["id"])
    ravi = bearer((await sign_up(api, "ravi@example.com"))["tokens"])
    for headers, name in ((asha, "Asha"), (ravi, "Ravi")):
        await log_everything(api, headers, name)
    await build(api, (await ask(api, asha)).json()["id"])
    async with api.db() as session:
        report_id = await session.scalar(
            select(UserReport.id).where(UserReport.description == "Asha report text")
        )
    noted = await api.client.put(
        f"/api/v1/admin/reports/{report_id}/note", json={"note": "Called Asha back"}, headers=await staff(api)
    )
    assert noted.status_code == 200, noted.text
    waiting = await start(api, asha, 100)  # an upload whose PUT never came
    await api.storage.write(f"staging/{waiting['id']}", b"x" * 100, "image/jpeg")
    before = await rows_holding(api, asha_id)
    assert {"user_workouts.user_id", "user_reports.reporter_user_id", "data_exports.user_id"} <= set(before)

    deleted = await delete_me(api, asha)

    assert (deleted.status_code, deleted.json()) == (202, {"store_subscription": None})
    assert (await api.client.get(ME, headers=asha)).status_code == 401
    refreshed = await api.client.post(
        "/api/v1/auth/refresh", json={"refresh_token": signed_up["tokens"]["refresh_token"]}
    )
    assert refreshed.status_code == 401
    assert (await login(api.client, "asha@example.com")).status_code == 401

    await run_purge(api, asha_id)

    assert await rows_holding(api, asha_id) == {}
    assert not [
        key for key in api.storage.objects if str(asha_id) in key or key == f"staging/{waiting['id']}"
    ]
    assert not [key async for key in api.app.state.redis.scan_iter(match=f"*:{asha_id}:*")]
    async with api.db() as session:
        report = await session.scalar(select(UserReport).where(UserReport.description == ""))
        log = await session.scalar(select(DeletionLog))
        actions = list(await session.scalars(select(AuditLog.action).order_by(AuditLog.created_at)))
    assert report is not None  # the report stays, without their words or the staff's note about them
    assert (report.reporter_user_id, report.note) == (None, None)
    assert log is not None
    assert (log.user_id, log.purged_at is not None) == (asha_id, True)
    assert actions[-2:] == ["account.delete", "account.purge"]
    assert (await api.client.get("/api/v1/workouts", headers=ravi)).json()["items"]  # Ravi's are untouched


async def test_a_purge_run_twice_changes_nothing(api: Api) -> None:
    user_id, body = await app_user(api)
    await delete_me(api, bearer(body["tokens"]))

    await run_purge(api, user_id)
    await run_purge(api, user_id)

    async with api.db() as session:
        assert await session.scalar(select(func.count()).select_from(DeletionLog)) == 1


@pytest.mark.parametrize(
    ("body", "field", "key"),
    [
        ({"password": "not-my-password"}, "password", "errors.password_wrong"),
        ({"password": None}, "password", "errors.field_required"),
        ({"confirm": "delete"}, "confirm", None),
    ],
)
async def test_the_password_and_the_typed_word_are_checked(
    api: Api, body: dict[str, Any], field: str, key: str | None
) -> None:
    _, signed = await app_user(api)
    headers = bearer(signed["tokens"])

    refused = await delete_me(api, headers, **body)

    assert (refused.status_code, error_code(refused)) == (422, "validation_failed")
    assert field in refused.json()["error"]["fields"]
    if key:
        assert refused.json()["error"]["fields"][field]["key"] == key
    assert (await api.client.get(ME, headers=headers)).status_code == 200


async def test_the_last_active_admin_cant_delete_their_account(api: Api) -> None:
    await make_staff(api, "admin", "first.admin@example.com")
    first = bearer((await login(api.client, "first.admin@example.com")).json()["tokens"])

    alone = await delete_me(api, first)
    await make_staff(api, "admin", "second.admin@example.com")
    with_another = await delete_me(api, first)

    assert alone.status_code == 409
    assert alone.json()["error"]["details"] == {"reason": "last_admin"}
    assert with_another.status_code == 202


async def test_a_renewing_store_subscription_is_named_not_a_blocker(store_api: Api) -> None:
    api = store_api
    user_id, body = await app_user(api)
    async with api.db() as session:
        now = datetime.now(UTC)
        session.add(
            Subscription(
                user_id=user_id,
                store="app_store",
                product_id=await session.scalar(select(SubscriptionProduct.id).limit(1)),
                status="active",
                original_transaction_ref="2000000-test-only",
                started_at=now,
                current_period_end=now + timedelta(days=30),
                auto_renews=True,
                environment="production",
                last_verified_at=now,
            )
        )
        await session.commit()

    deleted = await delete_me(api, bearer(body["tokens"]))

    assert (deleted.status_code, deleted.json()) == (202, {"store_subscription": "app_store"})


async def test_the_admins_delete_queues_the_same_purge(api: Api) -> None:
    admin = await staff(api)
    user_id, _ = await app_user(api)

    await api.client.request(
        "DELETE", f"/api/v1/admin/users/{user_id}", headers=admin, json={"typed_email": "asha@example.com"}
    )

    assert await api.app.state.redis.exists(f"arq:job:purge_account:{user_id}")
    await run_purge(api, user_id)
    assert await rows_holding(api, user_id) == {}
    assert (await login(api.client, "asha@example.com")).status_code == 401


async def test_a_staff_members_purge_keeps_what_they_edited_unnamed(catalog_api: Api) -> None:
    api = catalog_api
    await make_staff(api, "content_editor", "editor@example.com")
    editor = bearer((await login(api.client, "editor@example.com")).json()["tokens"])
    async with api.db() as session:
        editor_id = await session.scalar(select(User.id).where(User.email == "editor@example.com"))
        await session.execute(
            update(Exercise).where(Exercise.key == "face_pull").values(updated_by=editor_id)
        )
        await session.merge(Configuration(key=ConfigKey.COACH_ENABLED, value=True, updated_by=editor_id))
        await session.commit()
    assert editor_id is not None

    assert (await delete_me(api, editor)).status_code == 202
    await run_purge(api, editor_id)

    assert await rows_holding(api, editor_id) == {}
    async with api.db() as session:
        assert (
            await session.scalar(
                select(func.count()).select_from(Exercise).where(Exercise.key == "face_pull")
            )
            == 1
        )
        assert (
            await session.execute(text("SELECT value FROM configuration WHERE key = 'coach_enabled'"))
        ).scalar() is True


# --- fix round 1 (2026-12-12) ---


async def test_a_guessed_password_is_limited_and_refused_while_sign_in_is_paused(api: Api) -> None:
    """A stolen session can't guess the password here: 5 tries a minute per person, the failures count
    toward the sign-in pause, and while it lasts the password isn't checked: 429 with the pause's time left
    (user decision 2026-12-12), and the right password doesn't extend the pause."""
    _, signed = await app_user(api)
    headers = bearer(signed["tokens"])

    guesses = [
        (await delete_me(api, headers, password=f"guess-{number}-xyz")).status_code for number in range(30)
    ]
    for number in range(10):  # the pause starts after 10 failed sign-ins in an hour
        await login(api.client, "asha@example.com", f"wrong-{number}-xyz")
    await delete_matching(api.app.state.redis, "*account_delete*")  # the minute's tries are up
    pauses = await shorten_pauses(api, 100)
    paused = await delete_me(api, headers)

    assert guesses[:5] == [422] * 5
    assert set(guesses[5:]) == {429}
    assert (paused.status_code, paused.json()["error"]["code"]) == (429, "rate_limited")
    assert 0 < paused.json()["error"]["params"]["retry_after_s"] <= 100
    assert paused.headers["Retry-After"] == str(paused.json()["error"]["params"]["retry_after_s"])
    assert [await api.app.state.redis.ttl(key) for key in pauses] <= [100] * len(pauses)  # not extended
    assert (await api.client.get(ME, headers=headers)).status_code == 200  # still open


async def shorten_pauses(api: Api, seconds: int) -> list[str]:
    """Sets every sign-in pause to end in `seconds`, so a test can see that a request doesn't extend it."""
    redis = api.app.state.redis
    pauses = [key async for key in redis.scan_iter("login_pause:*")]
    for key in pauses:
        await redis.expire(key, seconds)
    assert pauses
    return pauses


async def test_closing_sends_a_notice_with_no_data_to_the_accounts_address(api: Api) -> None:
    """User decision 2026-12-12: "Your workoutIQ account was deleted", with where to write if it wasn't them
    (the grievance contact's email) and nothing of the person's."""
    await save_config(api, ConfigKey.GRIEVANCE_CONTACT, CONTACT)
    _, signed = await app_user(api)
    admin = await staff(api)
    other_id, _ = await app_user(api, "ravi@example.com")

    await delete_me(api, bearer(signed["tokens"]))
    await api.client.request(
        "DELETE", f"/api/v1/admin/users/{other_id}", headers=admin, json={"typed_email": "ravi@example.com"}
    )

    notices = [(sent.to, sent.params) for sent in api.outbox.sent if sent.template == "account_deleted"]
    assert notices == [
        ("asha@example.com", {"support_email": "privacy@example.com"}),
        ("ravi@example.com", {"support_email": "privacy@example.com"}),
    ]


async def test_closing_fails_a_running_export_and_its_build_keeps_nothing(api: Api) -> None:
    _, signed = await app_user(api)
    headers = bearer(signed["tokens"])
    started = (await ask(api, headers)).json()

    await delete_me(api, headers)
    async with api.db() as session:
        assert await session.scalar(select(DataExport.status)) == "failed"  # at close, before any build
    await build(api, started["id"])

    assert not [key for key in api.storage.objects if key.startswith("exports/")]
    assert [sent.template for sent in api.outbox.sent if sent.template == "export_ready"] == []


async def test_an_account_closed_during_its_build_gets_no_file_and_no_email(api: Api) -> None:
    _, signed = await app_user(api)
    headers = bearer(signed["tokens"])
    started = (await ask(api, headers)).json()

    class CloseWhileWriting(MemoryStorage):
        async def write_file(self, key: str, path: Path, content_type: str) -> None:
            await super().write_file(key, path, content_type)
            assert (await delete_me(api, headers)).status_code == 202

    storage = CloseWhileWriting()
    async with api.db() as session:
        meta = MetaService(session, api.app.state.configuration)
        await ExportService(session, storage, api.app.state.redis, meta).build(
            uuid.UUID(started["id"]), api.outbox
        )

    async with api.db() as session:
        assert await session.scalar(select(DataExport.status)) == "failed"
    assert storage.objects == {}  # the finished file was deleted again
    assert [sent.template for sent in api.outbox.sent if sent.template == "export_ready"] == []


async def test_the_person_deletes_all_their_coach_chats(api: Api) -> None:
    """`DELETE /v1/me/coach-chats` (API.md §16): every conversation and message of the caller, nobody
    else's; 204 again when there is nothing left."""
    asha = await signed_in(api, "asha@example.com")
    ravi = await signed_in(api, "ravi@example.com")
    for headers, key in ((asha, "a1"), (asha, "a2"), (ravi, "r1")):
        await coach_chat(api.client, headers, key=key, message="I have chest pain")

    first = await api.client.delete(f"{ME}/coach-chats", headers=asha)
    again = await api.client.delete(f"{ME}/coach-chats", headers=asha)

    assert (first.status_code, again.status_code) == (204, 204)
    assert (await api.client.get(CONVERSATIONS, headers=asha)).json()["items"] == []
    assert len((await api.client.get(CONVERSATIONS, headers=ravi)).json()["items"]) == 1
    async with api.db() as session:
        assert await session.scalar(select(func.count()).select_from(CoachMessage)) == 2  # Ravi's two
