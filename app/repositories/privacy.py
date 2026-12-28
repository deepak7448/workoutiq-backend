"""Data exports, account deletion and the retention sweeps (ARCHITECTURE §18, DATA_MODEL §15, §16).

The export reads select only the whitelisted columns, labelled with their export names, one query per table
and every one filtered by the owner's `user_id`; `tz_offset_min` comes along to put a time back in the
person's local time (the service drops it)."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Select,
    SQLColumnExpression,
    Text,
    and_,
    cast,
    delete,
    func,
    literal,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import INTERVAL, UUID, insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.activity import ActivityDailySummary, ActivityGoal, ActivitySession, ConnectedHealthSource
from app.models.admin import UserReport
from app.models.auth import AuditLog, EmailCode, RefreshToken, User, UserRole
from app.models.billing import Subscription, SubscriptionEvent, SubscriptionProduct
from app.models.body import BodyMeasurement, ProgressPhoto
from app.models.catalogue import STRENGTH_TYPES, MediaUpload
from app.models.coach import CoachConversation, CoachMessage, CoachUsageDaily
from app.models.configuration import Configuration
from app.models.imports import HeartRateSummary, ImportedWorkout
from app.models.notifications import NotificationPreferences
from app.models.nutrition import FoodPortion, NutritionFood, UserFood, UserMeal, WaterLog
from app.models.privacy import RUNNING_EXPORT, DataExport, DeletionLog
from app.models.workouts import ProgressRecord, UserWorkout, WorkoutExercise, WorkoutSet
from app.repositories.nutrition import FOOD_REF, PORTION_REF
from app.repositories.own_exercises import EXERCISE_REF, EXERCISE_TYPE, join_exercises

Rows = list[dict[str, Any]]


async def as_dicts[*Columns](session: AsyncSession, query: Select[*Columns]) -> Rows:
    return [dict(row._mapping) for row in await session.execute(query)]


# --- data exports ---


async def running_export(session: AsyncSession, user_id: uuid.UUID) -> DataExport | None:
    query = select(DataExport).where(DataExport.user_id == user_id, DataExport.status.in_(RUNNING_EXPORT))
    return await session.scalar(query)


async def fail_running_exports(session: AsyncSession, user_id: uuid.UUID) -> None:
    query = update(DataExport).where(DataExport.user_id == user_id, DataExport.status.in_(RUNNING_EXPORT))
    await session.execute(query.values(status="failed"))


async def add_export(session: AsyncSession, export: DataExport) -> None:
    session.add(export)
    await session.flush()  # the partial unique index refuses a second running export here


async def export(
    session: AsyncSession, export_id: uuid.UUID, user_id: uuid.UUID | None = None, lock: bool = False
) -> DataExport | None:
    """The person's own (`user_id`), or any for the worker."""
    query = select(DataExport).where(DataExport.id == export_id)
    if user_id is not None:
        query = query.where(DataExport.user_id == user_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return await session.scalar(query)


async def latest_export(session: AsyncSession, user_id: uuid.UUID) -> DataExport | None:
    query = select(DataExport).where(DataExport.user_id == user_id)
    return await session.scalar(query.order_by(DataExport.created_at.desc(), DataExport.id).limit(1))


# --- the export's content ---


async def active_email(session: AsyncSession, user_id: uuid.UUID) -> str | None:
    """None once the account is closed or suspended (or gone)."""
    return await session.scalar(select(User.email).where(User.id == user_id, User.status == "active"))


async def read_one_snapshot(session: AsyncSession) -> None:
    """The first statement of a transaction: every later read in it sees the same moment."""
    await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))


async def workouts(session: AsyncSession, user_id: uuid.UUID) -> Rows:
    query = (
        select(
            UserWorkout.local_id.label("id"),
            UserWorkout.client_uuid,
            UserWorkout.routine_ref.label("routine_id"),
            UserWorkout.name,
            UserWorkout.started_at,
            UserWorkout.tz_offset_min,
            UserWorkout.duration_s,
            UserWorkout.notes,
        )
        .where(UserWorkout.user_id == user_id)
        .order_by(UserWorkout.started_at, UserWorkout.id)
    )
    return await as_dicts(session, query)


async def sets(session: AsyncSession, user_id: uuid.UUID) -> Rows:
    """Every set of the person's workouts, in workout, exercise and set order, with its workout's client_uuid
    and the exercise's id. An exercise with no sets gives one row of nulls (`kg` is never null on a set)."""
    query = select(
        UserWorkout.client_uuid.label("workout"),
        WorkoutExercise.position.label("block"),
        WorkoutExercise.superset,
        EXERCISE_REF.label("exercise_id"),
        WorkoutSet.client_uuid,
        WorkoutSet.kg,
        WorkoutSet.reps,
        WorkoutSet.done,
        WorkoutSet.method,
        WorkoutSet.confidence,
        WorkoutSet.corrected,
        WorkoutSet.auto_reps,
    ).join(WorkoutExercise, WorkoutExercise.user_workout_id == UserWorkout.id)
    query = (
        join_exercises(query, WorkoutExercise.exercise_id, WorkoutExercise.user_exercise_id)
        .outerjoin(WorkoutSet, WorkoutSet.workout_exercise_id == WorkoutExercise.id)
        .where(UserWorkout.user_id == user_id)
        .order_by(UserWorkout.id, WorkoutExercise.position, WorkoutSet.position)
    )
    return await as_dicts(session, query)


async def imported_workouts(session: AsyncSession, user_id: uuid.UUID) -> Rows:
    query = (
        select(
            ImportedWorkout.source_record_id.label("id"),
            ImportedWorkout.source_platform,
            ImportedWorkout.type,
            ImportedWorkout.started_at,
            ImportedWorkout.tz_offset_min,
            ImportedWorkout.duration_s,
            ImportedWorkout.recorded_by,
            ImportedWorkout.note,
            ImportedWorkout.overlaps_workout_client_uuid,
            ImportedWorkout.duplicate_choice,
        )
        .where(ImportedWorkout.user_id == user_id)
        .order_by(ImportedWorkout.started_at, ImportedWorkout.id)
    )
    return await as_dicts(session, query)


async def progress_records(session: AsyncSession, user_id: uuid.UUID) -> Rows:
    """The person's current bests, as the server worked them out from their strength exercises."""
    key = EXERCISE_REF.label("exercise_id")
    query = select(
        key,
        ProgressRecord.record_type,
        ProgressRecord.value,
        ProgressRecord.kg,
        ProgressRecord.reps,
        ProgressRecord.achieved_at,
    )
    query = (
        join_exercises(query, ProgressRecord.exercise_id, ProgressRecord.user_exercise_id)
        .where(ProgressRecord.user_id == user_id, EXERCISE_TYPE.in_(STRENGTH_TYPES))
        .order_by(key, ProgressRecord.record_type)
    )
    return await as_dicts(session, query)


async def heart_rate(session: AsyncSession, user_id: uuid.UUID) -> Rows:
    query = select(
        HeartRateSummary.subject_kind,
        HeartRateSummary.subject_ref,
        HeartRateSummary.average_bpm,
        HeartRateSummary.max_bpm,
        HeartRateSummary.device_name.label("device"),
    ).where(HeartRateSummary.user_id == user_id)
    return await as_dicts(session, query)


async def measurements(session: AsyncSession, user_id: uuid.UUID) -> Rows:
    query = (
        select(
            BodyMeasurement.measured_on,
            BodyMeasurement.weight_kg,
            BodyMeasurement.chest_cm,
            BodyMeasurement.waist_cm,
            BodyMeasurement.arm_cm,
            BodyMeasurement.thigh_cm,
            BodyMeasurement.hip_cm,
        )
        .where(BodyMeasurement.user_id == user_id)
        .order_by(BodyMeasurement.measured_on)
    )
    return await as_dicts(session, query)


async def meals(session: AsyncSession, user_id: uuid.UUID) -> Rows:
    query = (
        select(
            UserMeal.client_id.label("id"),
            UserMeal.eaten_on,
            UserMeal.meal,
            FOOD_REF.label("food_id"),
            PORTION_REF.label("portion_id"),
            UserMeal.quantity,
            UserMeal.grams,
            UserMeal.kcal,
            UserMeal.protein_g,
            UserMeal.carbs_g,
            UserMeal.fat_g,
            UserMeal.logged_at,
        )
        .outerjoin(NutritionFood, NutritionFood.id == UserMeal.food_id)
        .outerjoin(FoodPortion, FoodPortion.id == UserMeal.portion_id)
        .outerjoin(UserFood, UserFood.id == UserMeal.user_food_id)
        .where(UserMeal.user_id == user_id)
        .order_by(UserMeal.eaten_on, UserMeal.id)
    )
    return await as_dicts(session, query)


async def water(session: AsyncSession, user_id: uuid.UUID) -> Rows:
    query = (
        select(WaterLog.day, WaterLog.glasses, WaterLog.glass_ml)
        .where(WaterLog.user_id == user_id)
        .order_by(WaterLog.day)
    )
    return await as_dicts(session, query)


async def photos(session: AsyncSession, user_id: uuid.UUID) -> Rows:
    query = (
        select(
            ProgressPhoto.id,
            ProgressPhoto.client_uuid,
            ProgressPhoto.taken_on,
            ProgressPhoto.width_px,
            ProgressPhoto.height_px,
            ProgressPhoto.object_key,
        )
        .where(ProgressPhoto.user_id == user_id)
        .order_by(ProgressPhoto.taken_on, ProgressPhoto.id)
    )
    return await as_dicts(session, query)


async def coach_messages(session: AsyncSession, user_id: uuid.UUID) -> Rows:
    """Each message with its conversation, oldest conversation first."""
    query = (
        select(
            CoachConversation.id.label("conversation_id"),
            CoachConversation.title,
            CoachConversation.created_at.label("conversation_created_at"),
            CoachMessage.role,
            CoachMessage.kind,
            CoachMessage.content,
            CoachMessage.created_at,
        )
        .join(CoachMessage, CoachMessage.conversation_id == CoachConversation.id)
        .where(CoachConversation.user_id == user_id)
        .order_by(CoachConversation.created_at, CoachConversation.id, CoachMessage.created_at)
    )
    return await as_dicts(session, query)


async def coach_usage(session: AsyncSession, user_id: uuid.UUID) -> Rows:
    query = (
        select(
            CoachUsageDaily.day,
            CoachUsageDaily.messages,
            CoachUsageDaily.fixed_replies,
            CoachUsageDaily.tokens,
        )
        .where(CoachUsageDaily.user_id == user_id)
        .order_by(CoachUsageDaily.day)
    )
    return await as_dicts(session, query)


async def notification_preferences(session: AsyncSession, user_id: uuid.UUID) -> dict[str, Any] | None:
    columns = [
        column
        for name, column in NotificationPreferences.__table__.columns.items()
        if name not in ("user_id", "created_at", "updated_at")
    ]
    rows = await as_dicts(session, select(*columns).where(NotificationPreferences.user_id == user_id))
    return rows[0] if rows else None


async def activity(session: AsyncSession, user_id: uuid.UUID) -> dict[str, Rows]:
    connections = select(
        ConnectedHealthSource.platform,
        ConnectedHealthSource.status,
        ConnectedHealthSource.granted_types,
        ConnectedHealthSource.last_sync_at,
    ).where(ConnectedHealthSource.user_id == user_id)
    day_totals = (
        select(
            ActivityDailySummary.day,
            ActivityDailySummary.metric,
            ActivityDailySummary.value,
            ActivityDailySummary.source_platform,
        )
        .where(ActivityDailySummary.user_id == user_id)
        .order_by(ActivityDailySummary.day, ActivityDailySummary.metric)
    )
    sessions = (
        select(
            ActivitySession.source_platform,
            ActivitySession.source_record_id.label("id"),
            ActivitySession.session_type,
            ActivitySession.started_at,
            ActivitySession.tz_offset_min,
            ActivitySession.duration_s,
            ActivitySession.distance_m,
            ActivitySession.active_energy_kcal,
            ActivitySession.source_app,
        )
        .where(ActivitySession.user_id == user_id)
        .order_by(ActivitySession.started_at, ActivitySession.id)
    )
    goals = select(ActivityGoal.metric, ActivityGoal.target, ActivityGoal.period, ActivityGoal.active).where(
        ActivityGoal.user_id == user_id
    )
    return {
        "connections": await as_dicts(session, connections),
        "day_totals": await as_dicts(session, day_totals),
        "sessions": await as_dicts(session, sessions),
        "goals": await as_dicts(session, goals),
    }


async def subscriptions(session: AsyncSession, user_id: uuid.UUID) -> Rows:
    """The store's facts only: never the token's hash or Apple's transaction id."""
    query = (
        select(
            Subscription.store,
            SubscriptionProduct.key.label("product"),
            Subscription.status,
            Subscription.started_at,
            Subscription.current_period_end,
            Subscription.auto_renews,
            Subscription.environment,
        )
        .join(SubscriptionProduct, SubscriptionProduct.id == Subscription.product_id)
        .where(Subscription.user_id == user_id)
        .order_by(Subscription.started_at)
    )
    return await as_dicts(session, query)


async def subscription_events(session: AsyncSession, user_id: uuid.UUID) -> Rows:
    query = (
        select(SubscriptionEvent.store, SubscriptionEvent.event_type, SubscriptionEvent.received_at)
        .join(Subscription, Subscription.id == SubscriptionEvent.subscription_id)
        .where(Subscription.user_id == user_id)
        .order_by(SubscriptionEvent.received_at)
    )
    return await as_dicts(session, query)


async def reports(session: AsyncSession, user_id: uuid.UUID) -> Rows:
    """What the person wrote and where it stands; the staff's note is theirs, not the person's."""
    query = (
        select(
            UserReport.type,
            UserReport.status,
            UserReport.target_type,
            UserReport.target_id,
            UserReport.description,
            UserReport.platform,
            UserReport.app_version,
            UserReport.created_at,
            UserReport.resolved_at,
        )
        .where(UserReport.reporter_user_id == user_id)
        .order_by(UserReport.created_at)
    )
    return await as_dicts(session, query)


async def staff_roles(session: AsyncSession, user_id: uuid.UUID) -> Rows:
    """A staff member's role (none for anyone else). Not who granted it: that is another person."""
    query = select(
        UserRole.role, UserRole.created_at.label("granted_at"), UserRole.notifications_seen_at
    ).where(UserRole.user_id == user_id)
    return await as_dicts(session, query)


# --- account deletion ---


async def log_deletion(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Once per account: a second request (the admin after the person) keeps the first date."""
    await session.execute(insert(DeletionLog).values(user_id=user_id).on_conflict_do_nothing())


async def active_admins_for_update(session: AsyncSession) -> list[uuid.UUID]:
    """Locks every active admin account, so two admins deleting themselves at once wait for each other."""
    query = (
        select(User.id)
        .join(UserRole, UserRole.user_id == User.id)
        .where(UserRole.role == "admin", User.status == "active")
        .order_by(User.id)
        .with_for_update(of=User)
    )
    return list(await session.scalars(query))


async def staging_keys(session: AsyncSession, user_id: uuid.UUID) -> list[str]:
    """Staging files sit under `staging/`, not the person's folder, so the purge deletes them by name."""
    query = select(MediaUpload.staging_key).where(
        MediaUpload.user_id == user_id, MediaUpload.staging_key != ""
    )
    return list(await session.scalars(query))


async def erase_account(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Every row with the person's id goes: the `users` row's foreign keys cascade to their own rows and set
    staff references (catalogue edits, uploads, report assignments) to NULL. Their reports stay for the
    support team without the text they wrote or the staff's note about them (user decision 2026-12-12); the
    audit log keeps the bare id (no personal data)."""
    await session.execute(
        update(UserReport).where(UserReport.reporter_user_id == user_id).values(description="", note=None)
    )
    # No foreign key here (a setting outlives whoever saved it).
    await session.execute(
        update(Configuration).where(Configuration.updated_by == user_id).values(updated_by=None)
    )
    await session.execute(delete(User).where(User.id == user_id))


async def mark_purged(session: AsyncSession, user_id: uuid.UUID) -> None:
    query = update(DeletionLog).where(DeletionLog.user_id == user_id, DeletionLog.purged_at.is_(None))
    await session.execute(query.values(purged_at=func.now()))


async def take_unpurged(session: AsyncSession, requested_before: datetime, limit: int) -> list[uuid.UUID]:
    """Up to `limit` unfinished purges, fewest attempts first, and counts this attempt: an account whose
    purge keeps failing goes behind newer ones instead of filling every night's batch."""
    batch = (
        select(DeletionLog.id)
        .where(DeletionLog.purged_at.is_(None), DeletionLog.requested_at < requested_before)
        .order_by(DeletionLog.purge_attempts, DeletionLog.requested_at)
        .limit(limit)
        .scalar_subquery()
    )
    query = (
        update(DeletionLog)
        .where(DeletionLog.id.in_(batch))
        .values(purge_attempts=DeletionLog.purge_attempts + 1)
        .returning(DeletionLog.user_id)
    )
    return list(await session.scalars(query))


# --- retention (DATA_MODEL §16): each call handles one bounded batch and returns what it removed ---


async def delete_batch(
    session: AsyncSession, model: Any, where: ColumnElement[bool], limit: int
) -> list[Any]:
    """Deletes up to `limit` rows matching `where`; returns their ids."""
    batch = select(model.id).where(where).limit(limit).scalar_subquery()
    return list(await session.scalars(delete(model).where(model.id.in_(batch)).returning(model.id)))


def older_than(column: SQLColumnExpression[datetime], interval: str, amount: int) -> ColumnElement[bool]:
    """`column < now() - interval '<amount> <interval>'`, with Postgres doing the calendar (months are
    months, as in the audit trigger's `interval '2 years'`)."""
    # Sent as text and cast by Postgres: asyncpg would want a timedelta, which has no months.
    return column < func.now() - cast(literal(f"{amount} {interval}", Text), INTERVAL)


async def expired_tokens(session: AsyncSession, days: int, limit: int) -> list[uuid.UUID]:
    return await delete_batch(session, RefreshToken, older_than(RefreshToken.expires_at, "days", days), limit)


async def expired_codes(session: AsyncSession, days: int, limit: int) -> list[uuid.UUID]:
    return await delete_batch(session, EmailCode, older_than(EmailCode.expires_at, "days", days), limit)


async def old_uploads(session: AsyncSession, hours: int, limit: int) -> list[tuple[uuid.UUID, str | None]]:
    """Upload rows of any status past their time (a check arq gave up on, or never queued, stays `pending`),
    with their staging keys."""
    query = (
        select(MediaUpload.id, MediaUpload.staging_key)
        .where(older_than(MediaUpload.expires_at, "hours", hours))
        .limit(limit)
    )
    return [(row.id, row.staging_key or None) for row in await session.execute(query)]


async def stuck_uploads(session: AsyncSession, hours: int, limit: int) -> list[uuid.UUID]:
    """Uploads whose check has been `pending` this long (`updated_at` moves to pending when it is queued)."""
    query = (
        select(MediaUpload.id)
        .where(MediaUpload.status == "pending", older_than(MediaUpload.updated_at, "hours", hours))
        .limit(limit)
    )
    return list(await session.scalars(query))


async def delete_uploads(session: AsyncSession, ids: list[uuid.UUID]) -> None:
    await session.execute(delete(MediaUpload).where(MediaUpload.id.in_(ids)))


async def expired_export_files(session: AsyncSession, limit: int) -> list[tuple[uuid.UUID, str | None]]:
    """Ready exports past `expires_at`, with their files' keys."""
    query = (
        select(DataExport.id, DataExport.object_key)
        .where(DataExport.status == "ready", DataExport.expires_at < func.now())
        .limit(limit)
    )
    return [(row.id, row.object_key) for row in await session.execute(query)]


async def mark_exports_expired(session: AsyncSession, ids: list[uuid.UUID]) -> None:
    await session.execute(update(DataExport).where(DataExport.id.in_(ids)).values(status="expired"))


async def fail_stuck_exports(session: AsyncSession, hours: int, limit: int) -> list[uuid.UUID]:
    """Running exports whose job was lost (Redis emptied): `failed`, so the person can ask again."""
    batch = (
        select(DataExport.id)
        .where(DataExport.status.in_(RUNNING_EXPORT), older_than(DataExport.created_at, "hours", hours))
        .limit(limit)
        .scalar_subquery()
    )
    query = update(DataExport).where(DataExport.id.in_(batch)).values(status="failed")
    return list(await session.scalars(query.returning(DataExport.id)))


async def old_exports(session: AsyncSession, days: int, limit: int) -> list[uuid.UUID]:
    """Never a `ready` row: its file may still be in the bucket (the file sweep marks it `expired` once the
    file is gone), and nothing would point at the file any more."""
    where = (DataExport.status != "ready") & older_than(DataExport.created_at, "days", days)
    return await delete_batch(session, DataExport, where, limit)


async def old_audit_rows(session: AsyncSession, months: int, limit: int) -> list[uuid.UUID]:
    """The database refuses any row younger than 2 years (migration 0001), whatever `months` says."""
    return await delete_batch(session, AuditLog, older_than(AuditLog.created_at, "months", months), limit)


async def orphan_workout_heart_rates(
    session: AsyncSession, days: int, window_days: int, limit: int
) -> list[uuid.UUID]:
    """`workout` heart-rate summaries whose workout hasn't arrived `days` after them (security review L2).
    A workout's delete takes its summary with it, so this finds only ones that never had a workout. Only
    summaries between `days` and `days + window_days` old are looked at: older ones were already looked at
    on an earlier night, and without the bound every night would re-check every summary ever kept."""
    workout_arrived = (
        select(UserWorkout.id)
        .where(
            UserWorkout.user_id == HeartRateSummary.user_id,
            UserWorkout.client_uuid == cast(HeartRateSummary.subject_ref, UUID),
        )
        .exists()
    )
    where = and_(
        HeartRateSummary.subject_kind == "workout",
        older_than(HeartRateSummary.created_at, "days", days),
        ~older_than(HeartRateSummary.created_at, "days", days + window_days),
        ~workout_arrived,
    )
    return await delete_batch(session, HeartRateSummary, where, limit)


async def old_store_events(session: AsyncSession, months: int, limit: int) -> list[uuid.UUID]:
    where = older_than(SubscriptionEvent.received_at, "months", months)
    return await delete_batch(session, SubscriptionEvent, where, limit)
