"""Data export (API.md §16, ARCHITECTURE §18, DPDP access right).

The person asks (`POST /v1/me/export`); the worker (`build_data_export`) writes a zip to the private bucket:
`workoutiq-data.json` plus their progress photos and avatar. It is served through 5-minute links until
`expires_at` (`retention.export_file_hours`), then the nightly purge deletes the file.

The JSON is the server's own format (`workoutiq-server-export`, user decision 2026-12-12; every group's record
shape is in API.md §16): the groups of the phone's export (sync_privacy.json `export_fields`) that the server
holds, plus what only the server holds (`SERVER_ONLY`), and nothing of anyone else: every read is by the
owner's id.
"""

import asyncio
import json
import tempfile
import uuid
import zipfile
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import groupby
from operator import itemgetter
from pathlib import Path
from typing import Any

import structlog
from arq.connections import ArqRedis
from redis.exceptions import RedisError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.email import EmailClient, EmailMessage
from app.clients.storage import Storage
from app.core.errors import AppError
from app.core.instants import local_time
from app.core.messages import ErrorCode
from app.models.privacy import RUNNING_EXPORT
from app.models.privacy import DataExport as ExportRow
from app.repositories import identities, nutrition, own_exercises
from app.repositories import privacy as repo
from app.repositories.workouts import SET_FIELDS
from app.schemas.me import Goals, Profile, Settings
from app.schemas.privacy import DataExport
from app.services import rate_limit
from app.services.heart_rate import import_ref, workout_ref
from app.services.meta import MetaService
from app.services.nutrition import own_food_of
from app.services.own_exercises import own_exercise_of
from app.services.routines import RoutinesService
from app.services.users import PHOTO_LINK_TTL_S, UsersService, plan_of

log = structlog.get_logger()

BUILD_EXPORT_JOB = "build_data_export"
# Each export reads every row and photo of the person: a bound on that work, not a product choice.
# The app says this number in its text: `export_daily_limit` in copy_states.json. Change both.
EXPORTS_PER_DAY = 3
# A running export older than this lost its job (the queue was emptied, the worker died between tries): the
# next request and the nightly sweep mark it failed. Longer than a live job can run (3 tries of at most 15 min
# plus 90 s between them), so a slow export is never failed while it can still finish.
LOST_EXPORT_HOURS = 1
EXPORT_TYPE = "application/zip"
DATA_FILE = "workoutiq-data.json"
FORMAT = "workoutiq-server-export"  # not the phone's `workoutiq-export`: the record shapes differ
# Held only by the server, so not on the phone's list (API.md §16).
SERVER_ONLY = (
    "subscription",
    "activity",
    "progress_photos",
    "progress_records",
    "unmatched_heart_rate",
    "consents",
    "sign_in_links",
    "reports",
    "coach_usage",
    "staff_roles",
    # Not on the phone's list until the phone exports its own exercises and foods.
    "own_exercises",
    "own_foods",
)
TAPE = ("chest_cm", "waist_cm", "arm_cm", "thigh_cm", "hip_cm")

Rows = list[dict[str, Any]]
HeartRates = dict[tuple[str, str], dict[str, Any]]


def export_key(user_id: uuid.UUID, export_id: uuid.UUID) -> str:
    """Outside `users/{id}/` so the bucket can expire exports by prefix (`exports/`, 1 day)."""
    return f"exports/{user_id}/{export_id}.zip"


def export_running() -> AppError:
    return AppError(ErrorCode.CONFLICT, details={"reason": "export_running"})


def json_value(value: Any) -> Any:
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    raise TypeError(type(value).__name__)


def encode(document: dict[str, Any]) -> bytes:
    return json.dumps(document, default=json_value, ensure_ascii=False, indent=2).encode()


def in_local_time(row: dict[str, Any]) -> dict[str, Any]:
    """`started_at` with the offset the phone sent, as the app shows it (and its own export writes it)."""
    offset = row["tz_offset_min"]
    kept = {name: value for name, value in row.items() if name != "tz_offset_min"}
    return kept | {"started_at": local_time(row["started_at"], offset)}


def workouts_with_sets(
    workouts: Rows, sets: Rows, heart_rate: HeartRates, merged_imports: dict[uuid.UUID, str]
) -> Rows:
    """Workouts as the phone exports them: exercises with their sets, the heart-rate summary, and the import
    merged into it. `sets` come in workout, block and set order (a block without sets has one empty row)."""
    exercises: dict[uuid.UUID, Rows] = defaultdict(list)
    for (workout, _block), block_rows in groupby(sets, key=itemgetter("workout", "block")):
        rows = list(block_rows)
        done = [{name: row[name] for name in SET_FIELDS} for row in rows if row["kg"] is not None]
        first = rows[0]
        exercises[workout].append(
            {"exercise_id": first["exercise_id"], "sets": done, "superset": first["superset"]}
        )
    return [
        {
            **workout,
            "heart_rate": heart_rate.get(("workout", workout_ref(workout["client_uuid"]))),
            "merged_import_id": merged_imports.get(workout["client_uuid"]),
            "sample_data": False,  # the server never holds sample workouts
            "exercises": exercises[workout["client_uuid"]],
        }
        for workout in workouts
    ]


def imports_with_heart_rate(imports: Rows, workouts: Rows, heart_rate: HeartRates) -> Rows:
    """Each import names the workout it overlaps by the workout's local id (the phone's name for it)."""
    local_ids = {workout["client_uuid"]: workout["id"] or workout["client_uuid"] for workout in workouts}
    return [
        {
            **{name: value for name, value in row.items() if name != "overlaps_workout_client_uuid"},
            "overlaps_workout_id": local_ids.get(row["overlaps_workout_client_uuid"]),
            "sample_data": False,
            "heart_rate": heart_rate.get(("imported", import_ref(row["source_platform"], row["id"]))),
        }
        for row in imports
    ]


def unmatched_heart_rate(heart_rate: HeartRates, workouts: Rows, imports: Rows) -> Rows:
    """Summaries whose workout or import the server doesn't hold (the phone may send a summary first): still
    the person's data, so exported on their own."""
    matched = {("workout", workout_ref(row["client_uuid"])) for row in workouts} | {
        ("imported", import_ref(row["source_platform"], row["id"])) for row in imports
    }
    return [
        {"subject_kind": kind, "subject_ref": ref, **summary}
        for (kind, ref), summary in heart_rate.items()
        if (kind, ref) not in matched
    ]


def coach_chats(messages: Rows) -> Rows:
    chats = []
    for conversation_id, rows in groupby(messages, key=itemgetter("conversation_id")):
        conversation = list(rows)
        first = conversation[0]
        chats.append(
            {
                "id": conversation_id,
                "title": first["title"],
                "created_at": first["conversation_created_at"],
                "messages": [
                    {name: row[name] for name in ("role", "kind", "content", "created_at")}
                    for row in conversation
                ],
            }
        )
    return chats


def body_log(measured: Rows) -> dict[str, Rows]:
    return {
        "weight_log": [
            {"day": row["measured_on"], "kg": row["weight_kg"]} for row in measured if row["weight_kg"]
        ],
        "measurements": [
            {"day": row["measured_on"], **{name: row[name] for name in TAPE}}
            for row in measured
            if any(row[name] is not None for name in TAPE)
        ],
    }


def photo_files(photos: Rows) -> tuple[Rows, list[tuple[str, str]]]:
    """The photos' rows as exported (each names its file in the zip) and (name in the zip, object key)."""
    exported, files = [], []
    for photo in photos:
        name = f"photos/{photo['taken_on']}_{photo['id']}.webp"
        exported.append({key: value for key, value in photo.items() if key != "object_key"} | {"file": name})
        files.append((name, photo["object_key"]))
    return exported, files


class ExportService:
    def __init__(self, session: AsyncSession, storage: Storage, queue: ArqRedis, meta: MetaService) -> None:
        self.session = session
        self.storage = storage
        self.queue = queue
        self.meta = meta

    # --- the API ---

    async def request(self, user_id: uuid.UUID, export_id: uuid.UUID) -> DataExport:
        """One running export at a time (409 `export_running`); EXPORTS_PER_DAY started in any 24 h (429).
        A 409 never uses up one of the day's exports."""
        running = await repo.running_export(self.session, user_id)
        if running is not None and running.created_at > datetime.now(UTC) - timedelta(
            hours=LOST_EXPORT_HOURS
        ):
            raise export_running()
        if running is not None:
            running.status = "failed"
        row = ExportRow(id=export_id, user_id=user_id, status="queued")
        try:
            await repo.add_export(self.session, row)
        except IntegrityError:  # another request started one a moment ago
            raise export_running() from None
        # Counted once the row is in; a 429 here rolls it back (nothing is committed yet).
        await rate_limit.enforce(self.queue, f"exports:{user_id}", EXPORTS_PER_DAY, rate_limit.DAY_S)
        await self.session.commit()
        try:
            await self.queue.enqueue_job(
                BUILD_EXPORT_JOB, str(export_id), _job_id=f"{BUILD_EXPORT_JOB}:{export_id}"
            )
        except RedisError:
            # No job will build it: failed now, so the next request isn't refused as running.
            row.status = "failed"
            await self.session.commit()
            raise
        return await self.view(row)

    async def get(self, user_id: uuid.UUID, export_id: uuid.UUID) -> DataExport:
        row = await repo.export(self.session, export_id, user_id)
        if row is None:
            raise AppError(ErrorCode.NOT_FOUND)
        return await self.view(row)

    async def latest(self, user_id: uuid.UUID) -> DataExport | None:
        row = await repo.latest_export(self.session, user_id)
        return await self.view(row) if row else None

    async def replay(self, user_id: uuid.UUID, export_id: uuid.UUID) -> DataExport:
        """The same Idempotency-Key again: the first request's export, or 409 `export_running` while that
        request is still creating it."""
        row = await repo.export(self.session, export_id, user_id)
        if row is None:
            raise export_running()
        return await self.view(row)

    async def view(self, row: ExportRow) -> DataExport:
        """A file past its time reads `expired` at once, even before the nightly purge deletes it."""
        status, link = row.status, None
        if status == "ready" and row.object_key and row.expires_at and row.expires_at > datetime.now(UTC):
            link = await self.storage.presign_get(row.object_key, EXPORT_TYPE, PHOTO_LINK_TTL_S)
        elif status == "ready":
            status = "expired"
        return DataExport.model_validate(
            {
                "id": row.id,
                "status": status,
                "download_url": link,
                "expires_at": row.expires_at,
                "created_at": row.created_at,
            }
        )

    # --- the worker ---

    async def build(self, export_id: uuid.UUID, email: EmailClient) -> None:
        """Idempotent: a retry of a finished export does nothing. The reads hold no lock and the file is made
        with no transaction open; the row is locked again only to record the result. An account that closed
        or was suspended meanwhile gets no file and no email."""
        row = await repo.export(self.session, export_id, lock=True)
        if row is None or row.status not in RUNNING_EXPORT:
            return
        user_id = row.user_id
        if await repo.active_email(self.session, user_id) is None:
            row.status = "failed"
            await self.session.commit()
            return
        row.status = "building"
        await self.session.commit()
        document, files = await self.document(user_id)
        key = export_key(user_id, export_id)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "export.zip"
            await self.write_zip(path, document, files)
            await self.storage.write_file(key, path, EXPORT_TYPE)
        await self.finish(export_id, user_id, key, email)

    async def finish(self, export_id: uuid.UUID, user_id: uuid.UUID, key: str, email: EmailClient) -> None:
        """Keeps the file only if the export is still this build's (not failed by a newer request or the
        account closing, not deleted with the account) and the account is still active."""
        row = await repo.export(self.session, export_id, lock=True)
        address = await repo.active_email(self.session, user_id)
        if row is None or row.status != "building" or address is None:
            if row is not None and row.status == "building":
                row.status = "failed"
            await self.session.commit()
            await self.storage.delete(key)
            return
        hours = (await self.meta.retention()).export_file_hours
        row.status, row.object_key = "ready", key
        row.expires_at = datetime.now(UTC) + timedelta(hours=hours)
        await self.session.commit()
        message = EmailMessage(to=address, template="export_ready", params={"hours": str(hours)})
        try:
            await email.send(message)
        except RedisError as exc:  # the app shows it as ready anyway
            log.warning("email_not_queued", template="export_ready", error_type=type(exc).__name__)

    async def fail(self, export_id: uuid.UUID) -> None:
        """After the last try or the time limit: the export is `failed`, and a zip the build already wrote
        (the limit can pass after the upload) is deleted. A `ready` export keeps its file."""
        row = await repo.export(self.session, export_id, lock=True)
        if row is None or row.status == "ready":
            return
        if row.status in RUNNING_EXPORT:
            row.status = "failed"
        await self.session.commit()
        try:
            await self.storage.delete(export_key(row.user_id, export_id))  # a missing file is fine
        except Exception as exc:  # the bucket's 1-day rule on `exports/` is the backstop
            log.warning("export_file_not_deleted", error_type=type(exc).__name__)

    async def write_zip(self, path: Path, document: dict[str, Any], files: list[tuple[str, str]]) -> None:
        """One photo in memory at a time. Photos are WebP already, so they are stored, not compressed."""
        with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as archive:
            data = await asyncio.to_thread(encode, document)
            await asyncio.to_thread(archive.writestr, DATA_FILE, data, zipfile.ZIP_DEFLATED)
            for name, key in files:
                photo = await self.storage.read(key)
                await asyncio.to_thread(archive.writestr, name, photo)

    async def document(self, user_id: uuid.UUID) -> tuple[dict[str, Any], list[tuple[str, str]]]:
        """The export's JSON and its files as (name in the zip, object key). Read in one REPEATABLE READ
        transaction, so every group shows the same moment (a workout synced halfway through the reads can't
        appear without its sets)."""
        await repo.read_one_snapshot(self.session)
        people = UsersService(self.session, self.storage, self.meta)
        user = await people.load(user_id)
        # The stored profile, not `me_of`'s: that one signs a link to the avatar, which the zip holds instead.
        profile = Profile.model_validate(user.profile)
        settings = Settings.model_validate(user.settings)
        active_plan = user.profile.active_plan
        avatar_key = user.profile.avatar_object_key
        photos, files = photo_files(await repo.photos(self.session, user_id))
        if avatar_key:
            files.append(("avatar.webp", avatar_key))
        document = {
            "format": FORMAT,
            "exported_at": datetime.now(UTC),
            "sample_data": False,
            "profile": {
                "email": user.email,
                "plan": await plan_of(self.meta, user_id),
                **profile.model_dump(exclude={"active_program_id", "avatar_url"}),
                "avatar_file": "avatar.webp" if avatar_key else None,
            },
            "onboarding_answers": Goals.model_validate(user.goals).model_dump() if user.goals else None,
            "active_program_id": active_plan.key if active_plan else None,
            **await self.training(user_id),
            **await self.logs(user_id),
            "saved_muscles": settings.saved_muscles,
            "meal_plans": settings.meal_plans,
            "saved_programs": settings.saved_programs,
            "program_days": settings.program_days,
            "settings": {
                "theme": settings.theme,
                "language": settings.language,
                "units": profile.units,
                "activity_to_account": settings.activity_to_account,
                "water_target_glasses": settings.water_target_glasses,
                "notifications": await repo.notification_preferences(self.session, user_id),
            },
            "sync": {"heart_rate_to_account": settings.hr_to_account},
            "progress_photos": photos,
            **await self.server_only(user_id, people),
        }
        await self.session.commit()  # ends the read transaction before the files are written
        return document, files

    async def training(self, user_id: uuid.UUID) -> dict[str, Any]:
        """Workouts with their sets and heart rate, imports, and what is worked out from them."""
        session = self.session
        workouts = [in_local_time(row) for row in await repo.workouts(session, user_id)]
        sets = await repo.sets(session, user_id)
        imports = [in_local_time(row) for row in await repo.imported_workouts(session, user_id)]
        heart_rate: HeartRates = {
            (row["subject_kind"], row["subject_ref"]): {
                name: value for name, value in row.items() if name not in ("subject_kind", "subject_ref")
            }
            for row in await repo.heart_rate(session, user_id)
        }
        merged = {
            row["overlaps_workout_client_uuid"]: row["id"]
            for row in imports
            if row["duplicate_choice"] == "merge" and row["overlaps_workout_client_uuid"]
        }
        return {
            "workouts": workouts_with_sets(workouts, sets, heart_rate, merged),
            "imported_workouts": imports_with_heart_rate(imports, workouts, heart_rate),
            "unmatched_heart_rate": unmatched_heart_rate(heart_rate, workouts, imports),
            "progress_records": await repo.progress_records(session, user_id),
        }

    async def logs(self, user_id: uuid.UUID) -> dict[str, Any]:
        """Own exercises and foods, routines, favourites, body, food, water and the coach."""
        session = self.session
        routines = RoutinesService(session, self.meta)
        return {
            "own_exercises": [
                own_exercise_of(row).model_dump()
                for row in await own_exercises.own_exercises(session, user_id)
            ],
            "own_foods": [
                own_food_of(row).model_dump() for row in await nutrition.own_foods(session, user_id)
            ],
            "routines": [
                routine.model_dump(exclude={"updated_at"}) for routine in await routines.routines(user_id)
            ],
            "favourites": await routines.favorites(user_id),
            **body_log(await repo.measurements(session, user_id)),
            "food_log": await repo.meals(session, user_id),
            "water_log": await repo.water(session, user_id),
            "coach_chats": coach_chats(await repo.coach_messages(session, user_id)),
        }

    async def server_only(self, user_id: uuid.UUID, people: UsersService) -> dict[str, Any]:
        """What only the server holds (besides the photos, progress records and unmatched heart rate)."""
        session = self.session
        activity = await repo.activity(session, user_id)
        return {
            "subscription": {
                "subscriptions": await repo.subscriptions(session, user_id),
                "events": await repo.subscription_events(session, user_id),
            },
            "activity": activity | {"sessions": [in_local_time(row) for row in activity["sessions"]]},
            "consents": [consent.model_dump() for consent in (await people.list_consents(user_id)).items],
            "sign_in_links": [
                {"provider": link.provider, "linked_at": link.created_at}
                for link in await identities.list_links(session, user_id)
            ],
            "reports": await repo.reports(session, user_id),
            "coach_usage": await repo.coach_usage(session, user_id),
            "staff_roles": await repo.staff_roles(session, user_id),
        }
