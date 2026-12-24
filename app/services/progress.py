"""Personal records (progress.json `strength`), the same rules as the phone's `progress_math.dart strengthOf`.

Walk sessions oldest first; within each strength exercise of a session look only at done sets:
- every done set at 0 kg (bodyweight): the most reps in one set (`most_reps_bodyweight`);
- else the heaviest set (most kg, then more reps) and the best estimated 1RM (Epley, reps within
  `valid_reps`). A record is replaced only by a strictly better value, so ties keep the earlier set.
The estimated 1RM is an estimate and must be labelled so wherever it is shown.
"""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from itertools import groupby
from typing import Any, Self

from arq.connections import ArqRedis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.instants import local_time
from app.models.auth import User
from app.repositories import progress as repo
from app.repositories import workouts
from app.repositories.workouts import DoneSet
from app.schemas.progress import (
    Consistency,
    E1rmPoint,
    PersonalRecord,
    Progress,
    ProgressRange,
    StrengthSeries,
    WeekStats,
    WeightPoint,
    WeightTrend,
)
from app.services.meta import MetaService
from app.services.users import require_premium

ValidReps = tuple[int, int]
RANGE_WEEKS: dict[ProgressRange, int] = {"week": 1, "month": 4, "year": 52}
# progress.json body.weight_change: against the latest entry at least this long before the latest.
WEIGHT_CHANGE_GAP = timedelta(days=28)
# progress.json consistency.rate: over the last 8 finished weeks.
CONSISTENCY_WEEKS = 8


@dataclass(frozen=True)
class ProgressRules:
    """progress.json, read once at startup from fitzone-design/data (like the seed)."""

    valid_reps: ValidReps
    role_weight: dict[str, float]
    fatigued_hours: float
    fatigued_min_load: float
    recovering_hours: float
    load_window: timedelta

    @classmethod
    def from_json(cls, doc: dict[str, Any]) -> Self:
        recovery = doc["recovery"]
        thresholds = recovery["thresholds"]
        low, high = doc["strength"]["estimated_1rm"]["valid_reps"]
        return cls(
            valid_reps=(low, high),
            role_weight={role: float(weight) for role, weight in recovery["role_weight"].items()},
            fatigued_hours=thresholds["fatigued_hours"],
            fatigued_min_load=thresholds["fatigued_min_load"],
            recovering_hours=thresholds["recovering_hours"],
            load_window=timedelta(hours=thresholds["load_window_hours"]),
        )


@dataclass(frozen=True)
class Candidate:
    rank: tuple[float, ...]
    value: Decimal
    done_set: DoneSet


def e1rm(kg: Decimal, reps: int, valid_reps: ValidReps) -> float | None:
    """Epley: kg * (1 + reps / 30); 1 rep → kg. Only kg > 0 and reps within progress.json valid_reps."""
    low, high = valid_reps
    if kg <= 0 or not low <= reps <= high:
        return None
    return float(kg) if reps == 1 else float(kg) * (1 + reps / 30)


def personal_records(sets: Iterable[DoneSet], valid_reps: ValidReps) -> list[dict[str, Any]]:
    """`sets` in session order, as `workouts.strength_sets` returns them. Returns progress_records rows."""
    best: dict[tuple[uuid.UUID | None, uuid.UUID | None, str], Candidate] = {}

    def offer(record_type: str, candidate: Candidate) -> None:
        done = candidate.done_set
        key = (done.exercise_id, done.user_exercise_id, record_type)
        if key not in best or candidate.rank > best[key].rank:
            best[key] = candidate

    for _, grouped in groupby(sets, key=lambda done: (done.workout_id, done.exercise_position)):
        block = list(grouped)
        # max() keeps the first of equal sets, as the phone does.
        if all(done.kg == 0 for done in block):
            top = max(block, key=lambda done: done.reps)
            offer("most_reps_bodyweight", Candidate((top.reps,), Decimal(top.reps), top))
            continue
        heavy = max(block, key=lambda done: (done.kg, done.reps))
        offer("heaviest_set", Candidate((float(heavy.kg), heavy.reps), heavy.kg, heavy))
        estimates = [(value, done) for done in block if (value := e1rm(done.kg, done.reps, valid_reps))]
        if estimates:
            value, top = max(estimates, key=lambda pair: pair[0])
            offer("best_e1rm", Candidate((value,), Decimal(f"{value:.2f}"), top))

    return [
        {
            "exercise_id": exercise_id,
            "user_exercise_id": user_exercise_id,
            "record_type": record_type,
            "value": candidate.value,
            "kg": candidate.done_set.kg,
            "reps": candidate.done_set.reps,
            "workout_set_id": candidate.done_set.set_id,
            "achieved_at": candidate.done_set.started_at,
        }
        for (exercise_id, user_exercise_id, record_type), candidate in best.items()
    ]


# Longer than any queue backlog; an expired counter only means the next job rebuilds.
REVISION_TTL_S = 24 * 3600


REFRESH_PROGRESS_JOB = "refresh_progress_records"


def progress_revision_key(user_id: uuid.UUID | str) -> str:
    return f"progress_rev:{user_id}"


async def queue_records_rebuild(queue: ArqRedis, user_id: uuid.UUID) -> None:
    """After the commit, so the job sees the change. Each change queues a rebuild numbered by the person's
    revision counter; a job that finds a newer number skips, so a backlog collapses to its last job (a
    fixed arq job id would refuse the newest change while the previous job runs)."""
    key = progress_revision_key(user_id)
    async with queue.pipeline(transaction=True) as pipe:
        pipe.incr(key)
        pipe.expire(key, REVISION_TTL_S)
        revision, _ = await pipe.execute()
    await queue.enqueue_job(REFRESH_PROGRESS_JOB, str(user_id), revision)


async def refresh_records(session: AsyncSession, user_id: uuid.UUID, valid_reps: ValidReps) -> None:
    """Rebuilds the person's records from all their workouts (derived data, never typed in)."""
    await workouts.lock_progress(session, user_id)
    sets = await workouts.strength_sets(session, user_id)
    await workouts.replace_progress_records(session, user_id, personal_records(sets, valid_reps))
    await session.commit()


def monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def is_consistent(week: date, workouts: int, program_days: int, routine_days: list[date]) -> bool:
    """Planned days: the program's, plus each custom routine with a weekday made by that week's Monday."""
    planned = program_days + sum(1 for made in routine_days if made <= week)
    return workouts >= planned


class ProgressService:
    def __init__(self, session: AsyncSession, rules: ProgressRules, meta: MetaService) -> None:
        self.session = session
        self.rules = rules
        self.meta = meta

    async def records(self, user_id: uuid.UUID) -> list[PersonalRecord]:
        return [record_of(row) for row in await repo.records(self.session, user_id)]

    async def progress(self, user: User, span: ProgressRange, today: date | None, strength: bool) -> Progress:
        """DECISIONS D-19: the free plan reads the ranges in `plans.free_progress_ranges` (week and month);
        another range, or the strength series, is Premium while plan limits are on (D-24). Records and
        measurements are never limited."""
        plans = await self.meta.plans()
        if plans.limits_enabled and (strength or span not in plans.free_progress_ranges):
            await require_premium(self.meta, user.id)
        last = today or datetime.now(UTC).date()
        first = monday_of(last) - timedelta(weeks=RANGE_WEEKS[span] - 1)
        weeks = await self.weeks(user.id, first, last)
        program_days, routine_days = await repo.planned_days(self.session, user.id)
        finished = [week for week in weeks if not week.current][-CONSISTENCY_WEEKS:]
        consistent = [
            week
            for week in finished
            if is_consistent(week.week_start, week.workouts, program_days, routine_days)
        ]
        return Progress(
            range=span,
            first_day=first,
            last_day=last,
            weeks=weeks,
            consistency=Consistency(consistent_weeks=len(consistent), finished_weeks=len(finished)),
            weight_trend=await self.weight_trend(user.id, first, last),
            strength=await self.strength(user.id, first, last) if strength else None,
            prs=[
                record_of(row)
                for row in await repo.records(self.session, user.id)
                if first <= row.day <= last
            ],
        )

    async def weeks(self, user_id: uuid.UUID, first: date, last: date) -> list[WeekStats]:
        """Every week of the range from the person's first workout on (progress.json weekly_chart), empty
        weeks as zeros; none before the first workout."""
        started = await repo.first_day(self.session, user_id)
        if started is None:
            return []
        totals = {row.week_start: row for row in await repo.weekly_totals(self.session, user_id, first, last)}
        current = monday_of(last)
        week = max(monday_of(first), monday_of(started))
        weeks = []
        while week <= current:
            row = totals.get(week)
            weeks.append(
                WeekStats(
                    week_start=week,
                    current=week == current,
                    workouts=row.workouts if row else 0,
                    sets=row.sets if row else 0,
                    volume_kg=float(row.volume_kg) if row else 0,
                    minutes=row.seconds // 60 if row else 0,
                )
            )
            week += timedelta(weeks=1)
        return weeks

    async def weight_trend(self, user_id: uuid.UUID, first: date, last: date) -> WeightTrend:
        entries = [
            WeightPoint(measured_on=day, weight_kg=float(kg))
            for day, kg in await repo.weights(self.session, user_id, first, last)
        ]
        latest = await repo.latest_weight(self.session, user_id, last)
        if latest is None:
            return WeightTrend(entries=entries, change_kg=None, change_since=None)
        gap_before = latest.measured_on - WEIGHT_CHANGE_GAP
        reference = await repo.latest_weight(self.session, user_id, gap_before)
        if reference is None:
            return WeightTrend(entries=entries, change_kg=None, change_since=None)
        return WeightTrend(
            entries=entries,
            change_kg=float((latest.weight_kg - reference.weight_kg).quantize(Decimal("0.1"), ROUND_HALF_UP)),
            change_since=reference.measured_on,
        )

    async def strength(self, user_id: uuid.UUID, first: date, last: date) -> list[StrengthSeries]:
        rows = await repo.e1rm_series(self.session, user_id, first, last, self.rules.valid_reps)
        return [
            StrengthSeries(
                exercise_id=key,
                e1rm_series=[E1rmPoint(day=row.day, e1rm=round(row.e1rm, 2)) for row in group],
            )
            for key, group in groupby(rows, key=lambda row: row.key)
        ]


def record_of(row: Any) -> PersonalRecord:
    record = row.ProgressRecord
    return PersonalRecord(
        exercise_id=row.key,
        record_type=record.record_type,
        value=float(record.value),
        kg=float(record.kg),
        reps=record.reps,
        workout_set_id=record.workout_set_id,
        achieved_at=local_time(record.achieved_at, row.tz_offset_min),  # the workout's local time
    )
