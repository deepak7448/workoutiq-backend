"""The nightly `purge_expired` (DATA_MODEL §16, DECISIONS D-9) and the audit log's 2-year floor (migration
0017): each sweep removes only what is past its time, in bounded batches."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import DBAPIError
from structlog.testing import capture_logs

from app.clients.storage import DeleteFailed
from app.models.auth import AuditLog, EmailCode, RefreshToken, User
from app.models.billing import SubscriptionEvent
from app.models.catalogue import MediaUpload
from app.models.configuration import ConfigKey
from app.models.imports import HeartRateSummary
from app.models.privacy import DataExport, DeletionLog
from app.models.workouts import UserWorkout
from app.repositories import privacy as privacy_repo
from app.schemas.meta import CONFIG_DEFAULTS
from app.services import retention
from app.services.meta import MetaService
from app.services.retention import PurgeFailed
from app.worker.jobs.purge import purge_expired
from tests.admin.helpers import app_user
from tests.conftest import Api
from tests.fakes import MemoryStorage
from tests.helpers import bearer, save_config
from tests.integration.test_account_deletion import delete_me
from tests.integration.test_admin_config import patch, staff_headers
from tests.integration.test_uploads import start

pytestmark = pytest.mark.integration

# Either side of the 2-year floor, whatever the leap years.
OVER_2_YEARS = timedelta(days=740)
UNDER_2_YEARS = timedelta(days=720)


def worker_ctx(api: Api) -> dict[str, Any]:
    return {
        "sessionmaker": api.app.state.sessionmaker,
        "storage": api.storage,
        "redis": api.app.state.redis,
        "configuration": api.app.state.configuration,
    }


def audit_row(age: timedelta) -> AuditLog:
    return AuditLog(
        actor_role="admin",
        action="config.set",
        target_type="configuration",
        target_id="limits",
        created_at=datetime.now(UTC) - age,
    )


def export_row(user_id: uuid.UUID, status: str, age: timedelta, **values: Any) -> DataExport:
    return DataExport(user_id=user_id, status=status, created_at=datetime.now(UTC) - age, **values)


def store_event(event_id: str, age: timedelta) -> SubscriptionEvent:
    return SubscriptionEvent(
        store="google_play",
        event_id=event_id,
        event_type="test",
        payload={},
        received_at=datetime.now(UTC) - age,
    )


async def test_each_sweep_removes_only_what_is_past_its_time(api: Api) -> None:
    old_user, _ = await app_user(api, "old@example.com")
    new_user, body = await app_user(api, "new@example.com")
    waiting = await start(api, bearer(body["tokens"]), 100)
    stale = await start(api, bearer(body["tokens"]), 100)
    for upload in (waiting, stale):
        await api.storage.write(f"staging/{upload['id']}", b"x" * 100, "image/jpeg")
    await api.storage.write("exports/old.zip", b"zip", "application/zip")
    async with api.db() as session:
        long_ago = datetime.now(UTC) - timedelta(days=8)
        await session.execute(
            update(RefreshToken).where(RefreshToken.user_id == old_user).values(expires_at=long_ago)
        )
        await session.execute(
            update(EmailCode).where(EmailCode.user_id == old_user).values(expires_at=long_ago)
        )
        await session.execute(
            update(MediaUpload)
            .where(MediaUpload.id == uuid.UUID(stale["id"]))
            .values(expires_at=datetime.now(UTC) - timedelta(hours=25))
        )
        session.add_all(
            [
                audit_row(OVER_2_YEARS),
                audit_row(UNDER_2_YEARS),
                store_event("old", OVER_2_YEARS),
                store_event("new", timedelta(days=365)),
                # A ready file past its time; a job lost 7 hours ago; a row past its 30 days; one in time.
                export_row(
                    old_user,
                    "ready",
                    timedelta(days=2),
                    object_key="exports/old.zip",
                    expires_at=datetime.now(UTC) - timedelta(days=1),
                ),
                export_row(new_user, "building", timedelta(hours=7)),
                export_row(new_user, "failed", timedelta(days=31)),
                export_row(new_user, "failed", timedelta(days=29)),
            ]
        )
        await session.commit()

    await purge_expired(worker_ctx(api))

    async with api.db() as session:
        tokens = set(await session.scalars(select(RefreshToken.user_id)))
        codes = set(await session.scalars(select(EmailCode.user_id)))
        uploads = set(await session.scalars(select(MediaUpload.id)))
        audit = await session.scalar(select(func.count()).select_from(AuditLog))
        events = set(await session.scalars(select(SubscriptionEvent.event_id)))
        exports = sorted(await session.scalars(select(DataExport.status)))
    assert (tokens, codes) == ({new_user}, {new_user})
    assert uploads == {uuid.UUID(waiting["id"])}
    assert set(api.storage.objects) == {
        f"staging/{waiting['id']}"
    }  # the stale upload's and the export's gone
    assert audit == 1
    assert events == {"new"}
    assert exports == ["expired", "failed", "failed"]  # the stuck job failed; the 31-day row is gone


async def test_a_sweep_goes_through_the_backlog_in_batches(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retention, "PURGE_BATCH", 2)
    async with api.db() as session:
        session.add_all([store_event(f"e{number}", timedelta(days=1100)) for number in range(5)])
        await session.commit()

    await purge_expired(worker_ctx(api))

    async with api.db() as session:
        assert await session.scalar(select(func.count()).select_from(SubscriptionEvent)) == 0


async def test_the_database_refuses_to_change_or_delete_audit_rows_younger_than_2_years(api: Api) -> None:
    async with api.db() as session:
        session.add_all([audit_row(timedelta(days=365)), audit_row(timedelta(days=1100))])
        await session.commit()
    young = delete(AuditLog).where(AuditLog.created_at > datetime.now(UTC) - timedelta(days=730))

    for statement in (young, update(AuditLog).values(action="changed")):
        async with api.db() as session:
            with pytest.raises(DBAPIError, match="append-only"):
                await session.execute(statement)
    async with api.db() as session:
        await session.execute(
            delete(AuditLog).where(AuditLog.created_at < datetime.now(UTC) - timedelta(days=730))
        )
        await session.commit()
        assert await session.scalar(select(func.count()).select_from(AuditLog)) == 1


async def test_an_unfinished_account_purge_is_run_again(api: Api) -> None:
    user_id, body = await app_user(api)
    await delete_me(api, bearer(body["tokens"]))  # its queued job never runs here
    async with api.db() as session:
        await session.execute(update(DeletionLog).values(requested_at=datetime.now(UTC) - timedelta(hours=2)))
        await session.commit()

    await purge_expired(worker_ctx(api))

    async with api.db() as session:
        log = await session.scalar(select(DeletionLog))
        users = await session.scalar(text("SELECT count(*) FROM users WHERE id = :id"), {"id": user_id})
    assert log is not None
    assert log.purged_at is not None
    assert users == 0


async def test_retention_is_an_admin_setting_with_the_database_floor(api: Api) -> None:
    headers = await staff_headers(api)
    default = cast(dict[str, int], CONFIG_DEFAULTS[ConfigKey.RETENTION])

    too_short = await patch(api, headers, "retention", default | {"audit_log_months": 12})
    longer = await patch(api, headers, "retention", default | {"audit_log_months": 36})

    assert too_short.status_code == 422
    assert too_short.json()["error"]["fields"]["retention.audit_log_months"]["key"] == "errors.too_small"
    assert longer.status_code == 200
    assert longer.json()["values"]["retention"]["audit_log_months"] == 36
    assert longer.json()["limits_ranges"]["retention"]["audit_log_months"] == {"min": 24, "max": 120}


async def test_a_bad_saved_retention_keeps_the_default(api: Api) -> None:
    default = cast(dict[str, int], CONFIG_DEFAULTS[ConfigKey.RETENTION])
    await save_config(api, ConfigKey.RETENTION, default | {"audit_log_months": 1})

    async with api.db() as session:
        kept = await MetaService(session, api.app.state.configuration).retention()

    assert kept.model_dump() == default


# --- fix round 1 (2026-12-12): one failure never stops the rest ---


class StagingDown(MemoryStorage):
    """Storage that refuses to delete staging and export files (a permissions slip on those prefixes)."""

    async def delete(self, *keys: str) -> None:
        if any(key.startswith(("staging/", "exports/")) for key in keys):
            raise OSError("AccessDenied")
        await super().delete(*keys)


async def test_a_failing_sweep_keeps_its_rows_and_the_rest_still_run(api: Api) -> None:
    """The account purge (the legal duty) runs first and the other sweeps go on; the uploads and export files
    the storage wouldn't delete keep their rows, so the next night tries them again."""
    closed_id, closed = await app_user(api)
    _, body = await app_user(api, "ravi@example.com")
    stale = await start(api, bearer(body["tokens"]), 100)
    await delete_me(api, bearer(closed["tokens"]))
    storage = StagingDown()
    storage.objects = api.storage.objects
    await storage.write(f"staging/{stale['id']}", b"x" * 100, "image/jpeg")
    await storage.write("exports/old.zip", b"zip", "application/zip")
    async with api.db() as session:
        await session.execute(update(DeletionLog).values(requested_at=datetime.now(UTC) - timedelta(hours=2)))
        await session.execute(update(MediaUpload).values(expires_at=datetime.now(UTC) - timedelta(hours=25)))
        session.add_all(
            [
                store_event("old", OVER_2_YEARS),
                export_row(
                    closed_id,
                    "ready",
                    timedelta(days=2),
                    object_key="exports/old.zip",
                    expires_at=datetime.now(UTC) - timedelta(days=1),
                ),
            ]
        )
        await session.commit()
    ctx = worker_ctx(api) | {"storage": storage}

    with pytest.raises(PurgeFailed, match=r"^uploads$"):
        await purge_expired(ctx)  # the purge of the closed account deletes its export row first
    async with api.db() as session:
        users = await session.scalar(select(func.count()).select_from(User).where(User.id == closed_id))
        events = await session.scalar(select(func.count()).select_from(SubscriptionEvent))
        uploads = await session.scalar(select(func.count()).select_from(MediaUpload))
    assert (users, events, uploads) == (0, 0, 1)
    assert f"staging/{stale['id']}" in storage.objects

    await purge_expired(worker_ctx(api))  # the next night, storage back
    async with api.db() as session:
        assert await session.scalar(select(func.count()).select_from(MediaUpload)) == 0
    assert f"staging/{stale['id']}" not in api.storage.objects


async def test_an_expired_export_file_storage_refuses_keeps_its_row(api: Api) -> None:
    user_id, _ = await app_user(api)
    await api.storage.write("exports/old.zip", b"zip", "application/zip")
    async with api.db() as session:
        session.add(
            export_row(
                user_id,
                "ready",
                timedelta(days=2),
                object_key="exports/old.zip",
                expires_at=datetime.now(UTC) - timedelta(days=1),
            )
        )
        await session.commit()
    storage = StagingDown()
    storage.objects = api.storage.objects

    with pytest.raises(PurgeFailed):
        await purge_expired(worker_ctx(api) | {"storage": storage})
    async with api.db() as session:
        kept = await session.scalar(select(DataExport.status))
    await purge_expired(worker_ctx(api))
    async with api.db() as session:
        expired = await session.scalar(select(DataExport.status))

    assert (kept, expired) == ("ready", "expired")
    assert "exports/old.zip" not in api.storage.objects


async def test_a_failing_account_purge_doesnt_stop_the_next(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    stuck_id, stuck = await app_user(api, "stuck@example.com")
    healthy_id, healthy = await app_user(api, "healthy@example.com")
    for body in (stuck, healthy):
        await delete_me(api, bearer(body["tokens"]))
    async with api.db() as session:
        # The stuck one is older, so it comes first.
        for user_id, hours in ((stuck_id, 3), (healthy_id, 2)):
            await session.execute(
                update(DeletionLog)
                .where(DeletionLog.user_id == user_id)
                .values(requested_at=datetime.now(UTC) - timedelta(hours=hours))
            )
        await session.commit()
    delete_prefix = api.storage.delete_prefix

    async def refuse_one(prefix: str) -> None:
        if str(stuck_id) in prefix:
            raise OSError("AccessDenied")
        await delete_prefix(prefix)

    monkeypatch.setattr(api.storage, "delete_prefix", refuse_one)

    with pytest.raises(PurgeFailed, match=r"^accounts$"):
        await purge_expired(worker_ctx(api))

    async with api.db() as session:
        purged = {
            row.user_id: row.purged_at is not None for row in await session.scalars(select(DeletionLog))
        }
    assert purged == {stuck_id: False, healthy_id: True}  # the stuck one is tried again the next night


async def test_the_database_refuses_to_truncate_the_audit_log(api: Api) -> None:
    async with api.db() as session:
        session.add(audit_row(timedelta(days=1100)))
        await session.commit()

    async with api.db() as session:
        with pytest.raises(DBAPIError, match="append-only"):
            await session.execute(text("TRUNCATE audit_logs"))


# --- fix round 2 (2026-12-12) ---


async def test_a_failing_sweep_fails_the_job_after_every_sweep_ran(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The failure is visible (an error log naming the sweep, the arq job failed), and the later sweeps still
    ran first."""

    async def bug(*args: Any) -> Any:
        raise TypeError("bad call")

    monkeypatch.setattr(privacy_repo, "expired_tokens", bug)
    async with api.db() as session:
        session.add(store_event("old", OVER_2_YEARS))  # the last sweep's
        await session.commit()

    with capture_logs() as logs, pytest.raises(PurgeFailed, match=r"^refresh_tokens$"):
        await purge_expired(worker_ctx(api))

    async with api.db() as session:
        assert await session.scalar(select(func.count()).select_from(SubscriptionEvent)) == 0
    failures = [(entry["event"], entry["log_level"]) for entry in logs if entry["log_level"] == "error"]
    assert failures == [("purge_sweep_failed", "error"), ("purge_expired_incomplete", "error")]
    assert logs[-1]["failed"] == ["refresh_tokens"]
    assert logs[-1]["store_events"] == 1


async def test_an_old_ready_export_keeps_its_row_until_its_file_is_gone(api: Api) -> None:
    """Past `export_row_days`, a `ready` row isn't deleted while storage refuses its file: the row is what
    points at the file. Once the file goes it is `expired`, and deleted when old."""
    user_id, _ = await app_user(api)
    await api.storage.write("exports/u/e.zip", b"zip", "application/zip")
    async with api.db() as session:
        session.add(
            export_row(
                user_id,
                "ready",
                timedelta(days=31),
                object_key="exports/u/e.zip",
                expires_at=datetime.now(UTC) - timedelta(days=30),
            )
        )
        await session.commit()
    storage = StagingDown()
    storage.objects = api.storage.objects

    with pytest.raises(PurgeFailed, match=r"^export_files$"):
        await purge_expired(worker_ctx(api) | {"storage": storage})
    async with api.db() as session:
        kept = await session.scalar(select(DataExport.status))
    await purge_expired(worker_ctx(api))  # storage back: the file goes, the row is expired, then deleted

    async with api.db() as session:
        assert await session.scalar(select(func.count()).select_from(DataExport)) == 0
    assert kept == "ready"
    assert "exports/u/e.zip" not in api.storage.objects


class RefusesOne(MemoryStorage):
    """S3's answer when one object of a batch can't be deleted: the rest go, that one is listed as refused."""

    def __init__(self, refused: str) -> None:
        super().__init__()
        self.refused = refused

    async def delete(self, *keys: str) -> None:
        await super().delete(*(key for key in keys if key != self.refused))
        if self.refused in keys:
            raise DeleteFailed(1)


async def test_one_refused_file_doesnt_hold_back_the_rest_of_the_sweep(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(retention, "PURGE_BATCH", 2)
    _, body = await app_user(api)
    uploads = [await start(api, bearer(body["tokens"]), 100) for _ in range(5)]
    keys = [f"staging/{upload['id']}" for upload in uploads]
    async with api.db() as session:
        await session.execute(update(MediaUpload).values(expires_at=datetime.now(UTC) - timedelta(hours=25)))
        await session.commit()
        refused = await session.scalar(select(MediaUpload.staging_key).limit(1))
    assert refused is not None
    storage = RefusesOne(refused)
    for key in keys:
        await storage.write(key, b"x", "image/jpeg")

    with pytest.raises(PurgeFailed, match=r"^uploads$"):
        await purge_expired(worker_ctx(api) | {"storage": storage})

    async with api.db() as session:
        left = list(await session.scalars(select(MediaUpload.staging_key)))
    assert left == [refused]
    assert set(storage.objects) == {refused}


async def test_an_account_purge_deletes_the_staging_files_before_the_rows_that_name_them(api: Api) -> None:
    """If storage refuses them, the account's rows stay, so the next run still knows the keys."""
    user_id, body = await app_user(api)
    upload = await start(api, bearer(body["tokens"]), 100)
    key = f"staging/{upload['id']}"
    await api.storage.write(key, b"x", "image/jpeg")
    await delete_me(api, bearer(body["tokens"]))
    async with api.db() as session:
        await session.execute(update(DeletionLog).values(requested_at=datetime.now(UTC) - timedelta(hours=2)))
        await session.commit()
    storage = StagingDown()
    storage.objects = api.storage.objects

    with pytest.raises(PurgeFailed, match=r"^accounts$"):
        await purge_expired(worker_ctx(api) | {"storage": storage})
    async with api.db() as session:
        kept = await session.scalar(select(func.count()).select_from(User).where(User.id == user_id))
    await purge_expired(worker_ctx(api))

    async with api.db() as session:
        gone = await session.scalar(select(func.count()).select_from(User).where(User.id == user_id))
    assert (kept, gone) == (1, 0)
    assert key not in api.storage.objects


async def test_a_purge_that_keeps_failing_goes_behind_newer_ones(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(retention, "PURGES_PER_RUN", 1)
    stuck_id, stuck = await app_user(api, "stuck@example.com")
    newer_id, newer = await app_user(api, "newer@example.com")
    await delete_me(api, bearer(stuck["tokens"]))
    async with api.db() as session:
        await session.execute(update(DeletionLog).values(requested_at=datetime.now(UTC) - timedelta(days=2)))
        await session.commit()
    delete_prefix = api.storage.delete_prefix

    async def refuse_stuck(prefix: str) -> None:
        if str(stuck_id) in prefix:
            raise OSError("AccessDenied")
        await delete_prefix(prefix)

    monkeypatch.setattr(api.storage, "delete_prefix", refuse_stuck)
    with pytest.raises(PurgeFailed):
        await purge_expired(worker_ctx(api))  # the first night: only the stuck one, which fails
    await delete_me(api, bearer(newer["tokens"]))
    async with api.db() as session:
        await session.execute(
            update(DeletionLog)
            .where(DeletionLog.user_id == newer_id)
            .values(requested_at=datetime.now(UTC) - timedelta(hours=2))
        )
        await session.commit()

    await purge_expired(worker_ctx(api))  # the next night: the newer one first, though the stuck one is older

    async with api.db() as session:
        logs = {row.user_id: row for row in await session.scalars(select(DeletionLog))}
    assert (logs[stuck_id].purged_at, logs[stuck_id].purge_attempts) == (None, 1)
    assert logs[newer_id].purged_at is not None


def heart_rate(user_id: uuid.UUID, kind: str, ref: str, age: timedelta) -> HeartRateSummary:
    return HeartRateSummary(
        user_id=user_id,
        subject_kind=kind,
        subject_ref=ref,
        average_bpm=120,
        max_bpm=150,
        created_at=datetime.now(UTC) - age,
    )


async def test_a_workout_heart_rate_whose_workout_never_came_goes_after_30_days(api: Api) -> None:
    """Security review L2 (phase 11): only `workout` summaries with no workout, and only after 30 days. The
    sweep looks back 7 days past that (a missed week of nights still catches up), not at every summary ever
    kept; older ones were swept on their own nights."""
    user_id, _ = await app_user(api, "hr@example.com")
    arrived, never, late, past_window = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    async with api.db() as session:
        session.add(
            UserWorkout(
                user_id=user_id,
                client_uuid=arrived,
                name="Upper A",
                started_at=datetime.now(UTC) - timedelta(days=40),
                tz_offset_min=330,
                duration_s=1800,
            )
        )
        session.add_all(
            [
                heart_rate(user_id, "workout", str(arrived), timedelta(days=40)),
                heart_rate(user_id, "workout", str(never), timedelta(days=31)),
                heart_rate(user_id, "workout", str(late), timedelta(days=29)),  # may still come
                heart_rate(user_id, "workout", str(past_window), timedelta(days=38)),
                heart_rate(user_id, "imported", "health_connect:abc", timedelta(days=400)),
            ]
        )
        await session.commit()

    await purge_expired(worker_ctx(api))

    async with api.db() as session:
        kept = set(await session.scalars(select(HeartRateSummary.subject_ref)))
    assert kept == {str(arrived), str(late), str(past_window), "health_connect:abc"}
