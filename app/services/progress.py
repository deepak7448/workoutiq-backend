"""Personal records (progress.json `strength`), the same rules as the phone's `progress_math.dart strengthOf`.

Walk sessions oldest first; within each exercise of a session look only at done sets:
- every done set at 0 kg (bodyweight): the most reps in one set (`most_reps_bodyweight`);
- else the heaviest set (most kg, then more reps) and the best estimated 1RM (Epley, reps within
  `valid_reps`). A record is replaced only by a strictly better value, so ties keep the earlier set.
The estimated 1RM is an estimate and must be labelled so wherever it is shown.
"""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from itertools import groupby
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories import workouts
from app.repositories.workouts import DoneSet

ValidReps = tuple[int, int]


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
    """`sets` in session order, as `workouts.done_sets` returns them. Returns progress_records rows."""
    best: dict[tuple[uuid.UUID, str], Candidate] = {}

    def offer(record_type: str, candidate: Candidate) -> None:
        key = (candidate.done_set.exercise_id, record_type)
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
            "record_type": record_type,
            "value": candidate.value,
            "kg": candidate.done_set.kg,
            "reps": candidate.done_set.reps,
            "workout_set_id": candidate.done_set.set_id,
            "achieved_at": candidate.done_set.started_at,
        }
        for (exercise_id, record_type), candidate in best.items()
    ]


# Longer than any queue backlog; an expired counter only means the next job rebuilds.
REVISION_TTL_S = 24 * 3600


def progress_revision_key(user_id: uuid.UUID | str) -> str:
    return f"progress_rev:{user_id}"


async def refresh_records(session: AsyncSession, user_id: uuid.UUID, valid_reps: ValidReps) -> None:
    """Rebuilds the person's records from all their workouts (derived data, never typed in)."""
    await workouts.lock_progress(session, user_id)
    sets = await workouts.done_sets(session, user_id)
    await workouts.replace_progress_records(session, user_id, personal_records(sets, valid_reps))
    await session.commit()
