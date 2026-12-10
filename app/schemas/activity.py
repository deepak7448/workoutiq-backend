"""Activity: the phone's sync body, goals, connections and the summaries (API.md §9, §20).

DECISIONS D-8 option A: the phone sends each day's totals (as the health platform adds them up) and finished
sessions, never raw records. Day totals carry their unit and are converted to the stored unit when validated.
Unknown fields are ignored, so a newer phone can add fields."""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationInfo, field_validator

from app.core.errors import invalid_field
from app.core.instants import day_in_range, instant_in_range
from app.core.messages import FieldError
from app.schemas.imports import RECORD_ID_PATTERN, Platform
from app.schemas.workouts import MAX_FUTURE, NO_NUL

Metric = Literal["steps", "distance", "active_energy", "exercise_duration", "sleep_duration"]
Unit = Literal["count", "m", "km", "mi", "kcal", "kJ", "s", "min", "h"]
SessionType = Literal["walking", "running", "cycling", "other"]
# wearables.json `data_types` ids: the three the phone already asks for, plus one per activity metric.
GrantedType = Literal[
    "workouts_read",
    "workouts_write",
    "heart_rate_read",
    "steps_read",
    "distance_read",
    "active_energy_read",
    "exercise_duration_read",
    "sleep_read",
]
GoalMetric = Literal["steps", "active_minutes"]
GoalPeriod = Literal["daily", "weekly"]
ConnectionStatus = Literal["connected", "disconnected"]

# The permission each row needs in the person's `granted_types`; sessions are the platform's exercise
# sessions.
GRANT_FOR_METRIC: dict[str, GrantedType] = {
    "steps": "steps_read",
    "distance": "distance_read",
    "active_energy": "active_energy_read",
    "exercise_duration": "exercise_duration_read",
    "sleep_duration": "sleep_read",
}
SESSIONS_GRANT: GrantedType = "workouts_read"

# Stored units: steps count, distance m, active energy kcal, durations min. Each sent unit → stored units.
DURATION_UNITS = {"s": 1 / Decimal(60), "min": Decimal(1), "h": Decimal(60)}
UNITS: dict[str, dict[str, Decimal]] = {
    "steps": {"count": Decimal(1)},
    "distance": {"m": Decimal(1), "km": Decimal(1000), "mi": Decimal("1609.344")},
    "active_energy": {"kcal": Decimal(1), "kJ": 1 / Decimal("4.184")},
    "exercise_duration": DURATION_UNITS,
    "sleep_duration": DURATION_UNITS,
}
# The most one day can hold, in the stored unit: above any real day (a 500 km ride, 20,000 kcal), below a bug.
DAY_MAX = {
    "steps": 200_000,
    "distance": 500_000,
    "active_energy": 20_000,
    "exercise_duration": 1440,
    "sleep_duration": 1440,
}
# Before conversion: keeps a huge number from overflowing Decimal's precision (a 500).
MAX_SENT_VALUE = 1_000_000_000
CENT = Decimal("0.01")
MAX_DAYS, MAX_SESSIONS = 1000, 200
MAX_GRANTED_TYPES = 20
GOAL_MAX = {
    ("steps", "daily"): DAY_MAX["steps"],
    ("steps", "weekly"): 7 * DAY_MAX["steps"],
    ("active_minutes", "daily"): DAY_MAX["exercise_duration"],
    ("active_minutes", "weekly"): 7 * DAY_MAX["exercise_duration"],
}
# Health records end in the past; a day "tomorrow" is allowed for zones ahead of UTC (up to +14 h).
MAX_FUTURE_DAYS = timedelta(days=1)


def to_cents(value: Decimal) -> Decimal:
    """The one rounding path for stored activity numbers (the columns hold 2 decimals)."""
    return value.quantize(CENT, ROUND_HALF_UP)


def to_stored_unit(metric: str, value: Decimal, unit: str) -> Decimal:
    return to_cents(value * UNITS[metric][unit])


def within(value: Decimal | None, most: int) -> bool:
    return value is None or 0 <= value <= most


# A sync body is refused (422) only when it is malformed: wrong types, unknown values, too many rows. A row
# whose values are outside what a day or session can hold is rejected on its own (`out_of_range`), so one
# bad row never blocks the rest.


class DayTotal(BaseModel):
    """One metric's total for one local day (the health platform's own daily aggregate). `value: null` means
    the platform has no data for that day now (deleted on the phone): the stored row is deleted."""

    # Declared before `unit`, so its validator can read it.
    day: date
    metric: Metric
    unit: Unit
    value: Decimal | None  # in `unit`; to_stored_unit converts it

    @field_validator("unit")
    @classmethod
    def unit_fits_metric(cls, unit: str, info: ValidationInfo) -> str:
        metric = info.data.get("metric")
        if metric is not None and unit not in UNITS[metric]:
            raise invalid_field(FieldError.FIELD_INVALID)
        return unit

    def stored_value(self) -> Decimal | None:
        return None if self.value is None else to_stored_unit(self.metric, self.value, self.unit)

    def in_range(self) -> bool:
        if not day_in_range(self.day) or self.day > datetime.now(UTC).date() + MAX_FUTURE_DAYS:
            return False
        if self.value is None:
            return True
        if not within(self.value, MAX_SENT_VALUE):  # before converting: see MAX_SENT_VALUE
            return False
        stored = to_stored_unit(self.metric, self.value, self.unit)
        whole = self.metric != "steps" or stored == stored.to_integral_value()
        return stored <= DAY_MAX[self.metric] and whole


class SessionUpload(BaseModel):
    """A finished walking, running, cycling or other session from the health platform."""

    source_record_id: Annotated[str, Field(pattern=RECORD_ID_PATTERN)]
    type: SessionType
    started_at: AwareDatetime
    duration_s: int
    # null = the platform gave none (never 0 for missing).
    distance_m: Decimal | None = None
    active_energy_kcal: Decimal | None = None
    source_app: Annotated[str, Field(max_length=120, pattern=NO_NUL)] | None = None

    def in_range(self, max_duration_s: int) -> bool:
        """`max_duration_s`: the configured `limits.workout.max_duration_s`."""
        return (
            instant_in_range(self.started_at)
            and self.started_at <= datetime.now(UTC) + MAX_FUTURE
            and 1 <= self.duration_s <= max_duration_s
            and within(self.distance_m, DAY_MAX["distance"])
            and within(self.active_energy_kcal, DAY_MAX["active_energy"])
        )


RecordId = Annotated[str, Field(pattern=RECORD_ID_PATTERN)]


class ActivitySync(BaseModel):
    platform: Platform
    days: list[DayTotal] = Field(default_factory=list, max_length=MAX_DAYS)
    sessions: list[SessionUpload] = Field(default_factory=list, max_length=MAX_SESSIONS)
    # Sessions deleted on the phone: the stored copies from this platform are deleted.
    deleted_sessions: list[RecordId] = Field(default_factory=list, max_length=MAX_SESSIONS)


class Rejected(BaseModel):
    kind: Literal["day", "session"]
    index: int  # in the body's `days` or `sessions`
    code: str  # an ErrorCode: out_of_range or not_granted


class ActivitySyncResult(BaseModel):
    accepted: int  # new or changed
    unchanged: int  # already stored the same, or nothing to delete (also a row sent twice in one body)
    deleted: int  # rows removed by `value: null` days and `deleted_sessions`
    rejected: list[Rejected]


class ActivitySession(BaseModel):
    id: uuid.UUID
    source_platform: Platform
    source_record_id: str
    type: SessionType
    started_at: datetime  # with the offset the phone sent
    duration_s: int
    distance_m: float | None
    active_energy_kcal: float | None
    source_app: str | None


class ActivityTotals(BaseModel):
    """null = no data (nothing sent, or not allowed); a 0 is a real zero."""

    steps: int | None
    distance_m: float | None
    active_energy_kcal: float | None
    active_minutes: float | None  # the platform's exercise time
    sleep_minutes: float | None
    # Sessions that are not also an imported workout (those count in History, not twice).
    session_count: int | None
    session_minutes: float | None


class DailySummary(ActivityTotals):
    day: date
    sources: list[Platform]  # who sent the day's totals


class ActivityPeriod(BaseModel):
    """A week or a month: every day in order, and the totals over the days that have data."""

    first_day: date
    last_day: date
    days: list[DailySummary]
    totals: ActivityTotals


class HealthConnectionUpdate(BaseModel):
    granted_types: list[GrantedType] = Field(max_length=MAX_GRANTED_TYPES)


class ConnectedHealthSource(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    platform: Platform
    status: ConnectionStatus
    granted_types: list[GrantedType]
    last_sync_at: datetime | None


class ConnectionList(BaseModel):
    items: list[ConnectedHealthSource]


class SyncStatus(BaseModel):
    platforms: list[ConnectedHealthSource]


class GoalCreate(BaseModel):
    # Declared before `target`, so its validator can read them.
    metric: GoalMetric
    period: GoalPeriod
    target: Annotated[int, Field(ge=1)]

    @field_validator("target")
    @classmethod
    def within_reach(cls, target: int, info: ValidationInfo) -> int:
        metric, period = info.data.get("metric"), info.data.get("period")
        if metric and period and target > GOAL_MAX[(metric, period)]:
            raise invalid_field(FieldError.TOO_LARGE, max=GOAL_MAX[(metric, period)])
        return target


class GoalUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: Annotated[int, Field(ge=1)] | None = None
    active: bool | None = None


class ActivityGoal(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    metric: GoalMetric
    period: GoalPeriod
    target: int
    active: bool


class GoalList(BaseModel):
    items: list[ActivityGoal]
