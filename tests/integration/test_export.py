"""Data export (API.md §16, ARCHITECTURE §18): exactly the whitelisted fields, nothing of anyone else, one
running export at a time, a short-lived link, and an expiry."""

import asyncio
import io
import json
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from arq import Retry
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select, update
from structlog.testing import capture_logs

from app.api.idempotency import claim_key
from app.models.auth import AuthIdentity, User, UserRole
from app.models.privacy import DataExport
from app.repositories import privacy as privacy_repo
from app.services.export import FORMAT, LOST_EXPORT_HOURS, ExportService
from app.services.meta import MetaService
from app.services.progress import refresh_records
from app.worker.jobs.export import build_data_export
from tests.admin.test_people import send_report
from tests.conftest import Api
from tests.fakes import MemoryStorage
from tests.helpers import (
    PASSWORD,
    activity_ready,
    activity_session,
    coach_chat,
    day_total,
    error_code,
    import_body,
    put_heart_rate,
    put_import,
    put_sets,
    put_workout,
    save_heart_rate_to_account,
    signed_in,
    sync_activity,
    workout_body,
)
from tests.integration.test_auth_admin import make_staff
from tests.integration.test_nutrition_log import MEALS, MEASUREMENTS, entry
from tests.integration.test_own_items import OWN_EXERCISE_ID, OWN_FOOD_ID, put_own_exercise, put_own_food
from tests.integration.test_routines import put_routine
from tests.integration.test_uploads import image_bytes, upload

pytestmark = pytest.mark.integration

EXPORT = "/api/v1/me/export"
SUBSCRIPTION = (
    "store",
    "product",
    "status",
    "started_at",
    "current_period_end",
    "auto_renews",
    "environment",
)
ACTIVITY_SESSION = (
    "source_platform",
    "id",
    "session_type",
    "started_at",
    "duration_s",
    "distance_m",
    "active_energy_kcal",
    "source_app",
)
HEART_RATE = ("subject_kind", "subject_ref", "average_bpm", "max_bpm", "device")
REPORT = (
    "type",
    "status",
    "target_type",
    "target_id",
    "description",
    "platform",
    "app_version",
    "created_at",
    "resolved_at",
)
# A summary the phone sent before (or without) its workout.
LONE_WORKOUT = "0b8f6a9e-58c1-4b8e-9d55-2f9d7c1e4a10"
SYNC_PRIVACY = Path(__file__).resolve().parents[3] / "fitzone-design" / "data" / "sync_privacy.json"


async def ask(api: Api, headers: dict[str, str], key: str = "ik-1") -> Any:
    return await api.client.post(EXPORT, headers=headers | {"Idempotency-Key": key})


async def build(api: Api, export_id: str) -> None:
    """The worker's build, with the email going to the test outbox."""
    async with api.db() as session:
        meta = MetaService(session, api.app.state.configuration)
        exports = ExportService(session, api.storage, api.app.state.redis, meta)
        await exports.build(uuid.UUID(export_id), api.outbox)


async def exported(api: Api, headers: dict[str, str]) -> tuple[dict[str, Any], zipfile.ZipFile]:
    """Asks, builds and opens the export: its JSON and the zip."""
    started = (await ask(api, headers)).json()
    await build(api, started["id"])
    ready = (await api.client.get(f"{EXPORT}/{started['id']}", headers=headers)).json()
    assert ready["status"] == "ready", ready
    key = ready["download_url"].removeprefix("memory://get/").split("?")[0]
    archive = zipfile.ZipFile(io.BytesIO(api.storage.objects[key]))
    return json.loads(archive.read("workoutiq-data.json")), archive


def field_paths(node: Any, allowed: set[str], path: str = "") -> set[str]:
    """Every path in the export, written like sync_privacy.json `export_fields` (`workouts[].exercises[]…`);
    a path on the list is not looked into."""
    if path in allowed:
        return {path}
    if isinstance(node, dict):
        return set().union(
            *(field_paths(value, allowed, f"{path}.{name}" if path else name) for name, value in node.items())
        )
    if isinstance(node, list):
        return set().union(*(field_paths(item, allowed, f"{path}[]") for item in node))
    return {path}


OWN_EXERCISE = (
    "id",
    "client_uuid",
    "name",
    "equipment_id",
    "exercise_type",
    "unit",
    "primary_muscle_id",
    "own",
    "deleted",
    "updated_at",
)
# What only the server holds, field by field (API.md §16). `profile`, `routines` and the other groups the
# phone exports too are checked whole by sync_privacy.json; these aren't on its list, so they are spelled out.
SERVER_ONLY_FIELDS = {
    *(f"subscription.subscriptions[].{name}" for name in SUBSCRIPTION),
    *(f"subscription.events[].{name}" for name in ("store", "event_type", "received_at")),
    *(f"activity.connections[].{name}" for name in ("platform", "status", "granted_types[]", "last_sync_at")),
    *(f"activity.day_totals[].{name}" for name in ("day", "metric", "value", "source_platform")),
    *(f"activity.sessions[].{name}" for name in ACTIVITY_SESSION),
    *(f"activity.goals[].{name}" for name in ("metric", "target", "period", "active")),
    *(
        f"progress_photos[].{name}"
        for name in ("id", "client_uuid", "taken_on", "width_px", "height_px", "file")
    ),
    *(
        f"progress_records[].{name}"
        for name in ("exercise_id", "record_type", "value", "kg", "reps", "achieved_at")
    ),
    *(f"unmatched_heart_rate[].{name}" for name in HEART_RATE),
    *(f"consents[].{name}" for name in ("kind", "version", "accepted_at", "withdrawn_at")),
    *(f"sign_in_links[].{name}" for name in ("provider", "linked_at")),
    *(f"reports[].{name}" for name in REPORT),
    *(f"coach_usage[].{name}" for name in ("day", "messages", "fixed_replies", "tokens")),
    *(f"staff_roles[].{name}" for name in ("role", "granted_at", "notifications_seen_at")),
    # Own exercises and foods, until sync_privacy.json lists them (2026-12-24).
    *(f"own_exercises[].{name}" for name in OWN_EXERCISE),
    "own_exercises[].secondary_muscle_ids[]",
    *(f"own_foods[].{name}" for name in ("id", "client_uuid", "name", "own", "deleted", "updated_at")),
    *(f"own_foods[].per_100g.{name}" for name in ("kcal", "protein_g", "carbs_g", "fat_g")),
    *(f"own_foods[].serving.{name}" for name in ("label", "grams")),
    # The phone's own coach chats stay on the phone until its coach uses the server.
    *(f"coach_chats[].{name}" for name in ("id", "title", "created_at")),
    *(f"coach_chats[].messages[].{name}" for name in ("role", "kind", "content", "created_at")),
}


def account_fields() -> set[str]:
    """What the server may export: the `account` group, heart rate (the switch is on), the export's own
    fields, and what only the server holds."""
    privacy = json.loads(SYNC_PRIVACY.read_text())
    [account] = [group for group in privacy["storage"]["groups"] if group["id"] == "account"]
    # Its Activity items use the phone's names; SERVER_ONLY_FIELDS spells those groups out.
    [heart_rate] = [item for item in privacy["storage"]["switch_items"] if item["id"] == "heart_rate_summary"]
    return {
        *(field for item in [*account["items"], heart_rate] for field in item["export"]),
        *privacy["export_meta"],
        *SERVER_ONLY_FIELDS,
    }


async def log_everything(api: Api, headers: dict[str, str], name: str) -> None:
    """One of each kind of row the export reads, marked with `name`."""
    await save_heart_rate_to_account(api.client, headers)
    for fixture in ("manual", "camera_corrected"):
        body = workout_body(fixture, name=f"{name} {fixture}")
        body["exercises"][0]["superset"] = 1
        assert (await put_workout(api.client, headers, body)).status_code in (200, 201)
        assert (await put_sets(api.client, headers, body)).status_code == 200
    await put_heart_rate(api.client, headers, "workout", workout_body("manual")["client_uuid"])
    await put_heart_rate(api.client, headers, "workout", LONE_WORKOUT)
    await put_import(api.client, headers, "hc-1", import_body(note=f"{name} import"))
    await put_heart_rate(api.client, headers, "imported", "health_connect:hc-1")
    await put_routine(api, headers, "r1", name=f"{name} routine")
    await api.client.put("/api/v1/me/favorites/face_pull", headers=headers)
    await put_own_exercise(api, headers, OWN_EXERCISE_ID, name=f"{name} press")
    await put_own_food(api, headers, OWN_FOOD_ID, name=f"{name} dal")
    await api.client.post(
        MEASUREMENTS,
        json={"measured_on": "2026-12-03", "weight_kg": 75.4, "waist_cm": 81.5},
        headers=headers | {"Idempotency-Key": f"{name}-m"},
    )
    await api.client.post(MEALS, json=entry(), headers=headers | {"Idempotency-Key": f"{name}-meal"})
    await api.client.put(
        "/api/v1/nutrition/water/2026-12-03", json={"glass_ml": 250, "glasses": 6}, headers=headers
    )
    await coach_chat(api.client, headers, key=f"{name}-chat", message="I have chest pain")
    await upload(api, headers, image_bytes())
    await send_report(api, headers, description=f"{name} report text")
    me = (await api.client.get("/api/v1/me", headers=headers)).json()
    async with api.db() as session:  # the worker's rebuild after a workout sync
        await refresh_records(session, uuid.UUID(me["id"]), api.app.state.progress_rules.valid_reps)
        session.add(AuthIdentity(user_id=uuid.UUID(me["id"]), provider="google", subject=f"{name}-google-id"))
        await session.commit()


async def test_the_export_holds_exactly_the_whitelisted_fields_and_nothing_of_anyone_else(
    catalog_api: Api,
) -> None:
    api = catalog_api
    asha = await activity_ready(api, "asha@example.com")
    ravi = await activity_ready(api, "ravi@example.com")
    for headers, name in ((asha, "Asha"), (ravi, "Ravi")):
        await log_everything(api, headers, name)
        await sync_activity(
            api.client,
            headers,
            [day_total("2026-12-03", "steps", 8000, "count")],
            [activity_session(f"{name}-walk", "2026-12-03T07:00:00+05:30")],
        )

    document, archive = await exported(api, asha)

    allowed = account_fields()
    found = field_paths(document, allowed)
    assert found <= allowed
    # Every listed field is there, but for the groups this person has nothing in.
    assert {path.split("[")[0] for path in allowed - found} == {
        "subscription.subscriptions",
        "subscription.events",
        "activity.goals",
        "sync.activity_to_account",  # the phone's place for it; the server's is in `settings`
        "own_exercises",  # log_everything adds none of the person's own
        "own_foods",
        "staff_roles",  # an app user; test_a_staff_members_export_holds_their_role
    }
    assert document["format"] == FORMAT == "workoutiq-server-export"
    raw = archive.read("workoutiq-data.json").decode()
    assert "Ravi" not in raw  # every row of Ravi's is marked with the name, and the email is ravi@
    assert "ravi@" not in raw
    assert document["profile"]["email"] == "asha@example.com"
    assert [workout["name"] for workout in document["workouts"]] == ["Asha manual", "Asha camera_corrected"]
    assert document["workouts"][0]["heart_rate"]["average_bpm"] == 128
    assert document["workouts"][0]["started_at"] == "2026-11-08T18:30:00+05:30"  # the local time sent
    assert document["imported_workouts"][0]["heart_rate"]["max_bpm"] == 161
    assert document["workouts"][0]["exercises"][0]["superset"] == 1
    assert document["routines"][0]["exercises"][0]["superset"] is None  # put_routine sends none
    assert "count_corrections" not in document  # the counts themselves stay with each set (auto_reps)
    assert any(
        done["auto_reps"] for exercise in document["workouts"][1]["exercises"] for done in exercise["sets"]
    )
    assert [row["subject_ref"] for row in document["unmatched_heart_rate"]] == [LONE_WORKOUT]
    assert document["progress_records"]
    assert document["activity"]["sessions"][0]["started_at"] == "2026-12-03T07:00:00+05:30"
    [photo] = document["progress_photos"]
    assert set(archive.namelist()) == {"workoutiq-data.json", photo["file"]}
    assert archive.read(photo["file"])[:4] == b"RIFF"  # the stored WebP


async def test_a_second_export_waits_for_the_first_and_a_repeat_answers_the_first(api: Api) -> None:
    headers = await signed_in(api)

    first = await ask(api, headers, "ik-1")
    repeat = await ask(api, headers, "ik-1")
    second = await ask(api, headers, "ik-2")

    assert (first.status_code, first.json()["status"], first.json()["download_url"]) == (202, "queued", None)
    assert repeat.json()["id"] == first.json()["id"]
    assert second.status_code == 409
    assert second.json()["error"]["details"] == {"reason": "export_running"}
    assert (await api.client.post(EXPORT, headers=headers)).status_code == 422  # the key is required


async def test_three_exports_a_day(api: Api) -> None:
    headers = await signed_in(api)
    for number in range(3):
        started = (await ask(api, headers, f"ik-{number}")).json()
        await build(api, started["id"])

    fourth = await ask(api, headers, "ik-4")

    assert (fourth.status_code, error_code(fourth)) == (429, "rate_limited")
    assert "Retry-After" in fourth.headers


async def test_the_link_is_short_lived_and_the_file_expires(api: Api) -> None:
    headers = await signed_in(api)
    started = (await ask(api, headers)).json()
    await build(api, started["id"])

    ready = (await api.client.get(f"{EXPORT}/{started['id']}", headers=headers)).json()
    async with api.db() as session:
        await session.execute(update(DataExport).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        await session.commit()
    late = (await api.client.get(f"{EXPORT}/{started['id']}", headers=headers)).json()

    assert ready["download_url"].endswith("type=application/zip&expires=300")
    assert datetime.fromisoformat(ready["expires_at"]) - datetime.now(UTC) > timedelta(hours=23)
    assert (late["status"], late["download_url"]) == ("expired", None)
    [sent] = api.outbox.sent[-1:]
    assert (sent.template, sent.params) == ("export_ready", {"hours": "24"})


async def test_a_staff_members_export_holds_their_role(api: Api) -> None:
    await make_staff(api, "support", "riya@example.com")
    async with api.db() as session:
        user_id = await session.scalar(select(User.id).where(User.email == "riya@example.com"))
        assert user_id is not None
        await session.execute(
            update(UserRole)
            .where(UserRole.user_id == user_id)
            .values(notifications_seen_at=datetime.now(UTC))
        )
        await session.commit()
        document, _ = await ExportService(
            session, api.storage, api.app.state.redis, MetaService(session, api.app.state.configuration)
        ).document(user_id)

    [role] = document["staff_roles"]
    assert set(role) == {"role", "granted_at", "notifications_seen_at"}
    assert role["role"] == "support"
    assert role["notifications_seen_at"] is not None


async def test_another_persons_export_is_404(api: Api) -> None:
    asha = await signed_in(api, "asha@example.com")
    ravi = await signed_in(api, "ravi@example.com")
    started = (await ask(api, asha)).json()

    theirs = await api.client.get(f"{EXPORT}/{started['id']}", headers=ravi)
    unknown = await api.client.get(f"{EXPORT}/{uuid.uuid4()}", headers=asha)

    assert (theirs.status_code, unknown.status_code) == (404, 404)


async def latest(api: Api, headers: dict[str, str]) -> Any:
    """`GET /v1/me/export`, which must read like the export's own address."""
    response = await api.client.get(EXPORT, headers=headers)
    assert response.status_code == 200, response.text
    found = response.json()
    if found:
        own = (await api.client.get(f"{EXPORT}/{found['id']}", headers=headers)).json()
        assert own == found
    return found


async def test_the_latest_export_is_found_without_its_id(api: Api) -> None:
    """After a log-out or on another phone: none yet, running, ready, expired, then a newer that failed."""
    headers = await signed_in(api)
    none_yet = await latest(api, headers)

    first = (await ask(api, headers, "ik-1")).json()
    running = await latest(api, headers)
    await build(api, first["id"])
    ready = await latest(api, headers)
    async with api.db() as session:
        await session.execute(update(DataExport).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
        await session.commit()
    expired = await latest(api, headers)

    second = (await ask(api, headers, "ik-2")).json()
    newer = await latest(api, headers)
    async with api.db() as session:
        await session.execute(
            update(DataExport).where(DataExport.id == uuid.UUID(second["id"])).values(status="failed")
        )
        await session.commit()
    failed = await latest(api, headers)

    assert none_yet is None
    assert running == first
    assert (ready["id"], ready["status"]) == (first["id"], "ready")
    assert ready["download_url"].endswith("type=application/zip&expires=300")
    assert (expired["id"], expired["status"], expired["download_url"]) == (first["id"], "expired", None)
    assert newer == second
    assert (failed["id"], failed["status"]) == (second["id"], "failed")


async def test_the_latest_export_is_only_the_callers(api: Api) -> None:
    asha = await signed_in(api, "asha@example.com")
    ravi = await signed_in(api, "ravi@example.com")
    await ask(api, asha)

    assert await latest(api, ravi) is None
    assert (await api.client.get(EXPORT)).status_code == 401
    closed = await api.client.request(
        "DELETE", "/api/v1/me", json={"password": PASSWORD, "confirm": "DELETE"}, headers=asha
    )
    assert closed.status_code == 202
    assert (await api.client.get(EXPORT, headers=asha)).status_code == 401


def job_ctx(api: Api, storage: Any = None, job_try: int = 1, time_limit_s: float = 60) -> dict[str, Any]:
    return {
        "sessionmaker": api.app.state.sessionmaker,
        "storage": storage or api.storage,
        "redis": api.app.state.redis,
        "configuration": api.app.state.configuration,
        "job_try": job_try,
        "export_time_limit_s": time_limit_s,
    }


async def status_of(api: Api, export_id: str) -> str | None:
    async with api.db() as session:
        return await session.scalar(select(DataExport.status).where(DataExport.id == uuid.UUID(export_id)))


async def test_the_export_job_retries_then_marks_the_export_failed(api: Api) -> None:
    headers = await signed_in(api)
    started = (await ask(api, headers)).json()

    class BrokenStorage(MemoryStorage):
        async def write_file(self, key: str, path: Path, content_type: str) -> None:
            raise OSError("bucket unreachable")

    with pytest.raises(Retry):
        await build_data_export(job_ctx(api, BrokenStorage()), started["id"])
    await build_data_export(job_ctx(api, BrokenStorage(), job_try=3), started["id"])

    failed = (await api.client.get(f"{EXPORT}/{started['id']}", headers=headers)).json()
    assert failed["status"] == "failed"
    again = await ask(api, headers, "ik-2")
    assert again.status_code == 202


async def test_the_export_job_builds_and_a_rerun_changes_nothing(api: Api) -> None:
    headers = await signed_in(api)
    started = (await ask(api, headers)).json()

    await build_data_export(job_ctx(api), started["id"])
    async with api.db() as session:
        first = await session.scalar(select(DataExport.expires_at))
    await build_data_export(job_ctx(api), started["id"])

    async with api.db() as session:
        row = await session.scalar(select(DataExport))
    assert row is not None
    assert (row.status, row.expires_at) == ("ready", first)
    assert [key for key in api.storage.objects if key.startswith("exports/")] == [row.object_key]


class SlowStorage(MemoryStorage):
    def __init__(self) -> None:
        super().__init__()
        self.writing = asyncio.Event()

    async def write_file(self, key: str, path: Path, content_type: str) -> None:
        self.writing.set()
        await asyncio.sleep(30)


async def test_a_build_past_its_time_limit_is_failed_at_once(api: Api) -> None:
    """Not retried: the next try would take as long. The person can ask again."""
    headers = await signed_in(api)
    started = (await ask(api, headers)).json()

    await build_data_export(job_ctx(api, SlowStorage(), time_limit_s=0.2), started["id"])

    assert await status_of(api, started["id"]) == "failed"
    assert (await ask(api, headers, "ik-2")).status_code == 202


async def test_a_zip_written_before_the_time_limit_passed_is_deleted(api: Api) -> None:
    """The limit can pass after the upload, before the export is marked ready: no file is left behind."""
    headers = await signed_in(api)
    started = (await ask(api, headers)).json()

    class SlowAfterWriting(MemoryStorage):
        async def write_file(self, key: str, path: Path, content_type: str) -> None:
            await super().write_file(key, path, content_type)
            await asyncio.sleep(30)

    storage = SlowAfterWriting()
    await build_data_export(job_ctx(api, storage, time_limit_s=0.2), started["id"])

    assert await status_of(api, started["id"]) == "failed"
    assert storage.objects == {}


async def test_a_storage_error_deleting_a_failed_exports_zip_is_only_logged(api: Api) -> None:
    headers = await signed_in(api)
    started = (await ask(api, headers)).json()

    class BrokenStorage(MemoryStorage):
        async def write_file(self, key: str, path: Path, content_type: str) -> None:
            raise OSError("bucket unreachable")

        async def delete(self, *keys: str) -> None:
            raise OSError("bucket unreachable")

    with capture_logs() as logs:
        await build_data_export(job_ctx(api, BrokenStorage(), job_try=3), started["id"])

    assert await status_of(api, started["id"]) == "failed"
    assert {"event": "export_file_not_deleted", "error_type": "OSError", "log_level": "warning"} in logs


async def test_a_cancelled_build_is_left_running_for_arqs_rerun(api: Api) -> None:
    """The worker stopping for a deploy cancels the job; arq runs it again after the restart."""
    headers = await signed_in(api)
    started = (await ask(api, headers)).json()
    storage = SlowStorage()
    job = asyncio.create_task(build_data_export(job_ctx(api, storage), started["id"]))
    await storage.writing.wait()

    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job

    assert await status_of(api, started["id"]) == "building"
    await build_data_export(job_ctx(api), started["id"])  # the re-run
    assert await status_of(api, started["id"]) == "ready"


async def test_a_queue_failure_fails_the_export_so_the_next_request_starts(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = await signed_in(api)

    async def queue_down(*args: Any, **kwargs: Any) -> None:
        raise RedisConnectionError("blip")

    monkeypatch.setattr(api.app.state.redis, "enqueue_job", queue_down)
    refused = await ask(api, headers, "ik-1")
    monkeypatch.undo()
    again = await ask(api, headers, "ik-2")

    assert refused.status_code == 503
    assert again.status_code == 202
    async with api.db() as session:
        assert sorted(await session.scalars(select(DataExport.status))) == ["failed", "queued"]


async def test_an_abandoned_running_export_doesnt_block_a_new_one(api: Api) -> None:
    """A row still running long after any job could is failed by the next request; the old build, still
    going, then keeps nothing."""
    headers = await signed_in(api)
    first = (await ask(api, headers, "ik-1")).json()
    answers = []

    class NewRequestWhileWriting(MemoryStorage):
        async def write_file(self, key: str, path: Path, content_type: str) -> None:
            await super().write_file(key, path, content_type)
            async with api.db() as session:
                old = datetime.now(UTC) - timedelta(hours=LOST_EXPORT_HOURS, minutes=1)
                await session.execute(update(DataExport).values(created_at=old))
                await session.commit()
            answers.append((await ask(api, headers, "ik-2")).status_code)

    storage = NewRequestWhileWriting()
    async with api.db() as session:
        meta = MetaService(session, api.app.state.configuration)
        await ExportService(session, storage, api.app.state.redis, meta).build(
            uuid.UUID(first["id"]), api.outbox
        )

    assert answers == [202]
    assert await status_of(api, first["id"]) == "failed"
    assert storage.objects == {}
    assert [sent.template for sent in api.outbox.sent if sent.template == "export_ready"] == []


async def test_a_refused_request_doesnt_use_up_the_days_exports(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when two requests race: the one the database refuses (409) counts nothing."""
    headers = await signed_in(api)
    first = (await ask(api, headers, "ik-0")).json()
    seen_running = [(await ask(api, headers, "busy")).status_code]
    with monkeypatch.context() as race:  # as if the first request's row weren't committed yet
        race.setattr(privacy_repo, "running_export", AsyncMock(return_value=None))
        raced = [(await ask(api, headers, f"race-{number}")).status_code for number in range(3)]
    await build(api, first["id"])

    later = []
    for number in range(1, 4):
        response = await ask(api, headers, f"ik-{number}")
        later.append(response.status_code)
        if response.status_code == 202:
            await build(api, response.json()["id"])

    assert seen_running + raced == [409, 409, 409, 409]
    assert later == [202, 202, 429]  # 3 started in all


async def test_the_same_key_before_the_first_request_saved_its_export_is_409(api: Api) -> None:
    """The first request has claimed the key but not yet saved its row: the repeat says it is running."""
    headers = await signed_in(api)
    me = (await api.client.get("/api/v1/me", headers=headers)).json()
    await claim_key(api.app.state.redis, uuid.UUID(me["id"]), "export", "ik-1", "", str(uuid.uuid4()))

    repeat = await ask(api, headers, "ik-1")

    assert repeat.status_code == 409
    assert repeat.json()["error"]["details"] == {"reason": "export_running"}
