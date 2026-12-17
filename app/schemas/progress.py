"""Progress summaries, personal records and the recovery estimate (API.md §11, §12; progress.json rules).
Estimated 1RM and recovery are estimates and say so (`estimate: true`)."""

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel

ProgressRange = Literal["week", "month", "year"]
RecordType = Literal["heaviest_set", "best_e1rm", "most_reps_bodyweight"]
RecoveryStatus = Literal["no_data", "ready", "recovering", "fatigued"]


class PersonalRecord(BaseModel):
    exercise_id: str
    record_type: RecordType
    value: float  # kg, reps, or the estimated 1RM (an estimate)
    kg: float
    reps: int
    workout_set_id: uuid.UUID
    achieved_at: datetime


class WeekStats(BaseModel):
    """progress.json aggregation, for the person's local week (Monday first)."""

    week_start: date
    current: bool  # the week of `last_day`, not finished yet ("so far")
    workouts: int
    sets: int  # done sets
    volume_kg: float  # kg x reps over done sets of strength exercises; bodyweight adds 0
    minutes: int


class Consistency(BaseModel):
    """Finished weeks in the range with at least the planned days (progress.json consistency)."""

    consistent_weeks: int
    finished_weeks: int


class WeightPoint(BaseModel):
    measured_on: date
    weight_kg: float


class WeightTrend(BaseModel):
    entries: list[WeightPoint]  # in the range, oldest first
    # Latest weight minus the latest entry at least 28 days before it; null without one.
    change_kg: float | None
    change_since: date | None


class E1rmPoint(BaseModel):
    day: date
    e1rm: float


class StrengthSeries(BaseModel):
    exercise_id: str
    e1rm_series: list[E1rmPoint]


class Progress(BaseModel):
    range: ProgressRange
    first_day: date
    last_day: date
    estimate: Literal[True] = True
    weeks: list[WeekStats]
    consistency: Consistency
    weight_trend: WeightTrend
    # Premium (`?strength=true`, DECISIONS D-19); null otherwise.
    strength: list[StrengthSeries] | None
    prs: list[PersonalRecord]  # current records set within the range


class MuscleRecovery(BaseModel):
    muscle_id: str
    status: RecoveryStatus
    last_trained_at: datetime | None
    hours_since: float | None
    load_72h: float


class Recovery(BaseModel):
    estimate: Literal[True] = True
    as_of: datetime
    muscles: list[MuscleRecovery]
    suggestions: list[str]  # muscle groups that are ready, longest rested first
