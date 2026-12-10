"""Times with an offset, as the phone sends them ("2026-12-08T18:30:00+05:30"), and calendar days, checked to
a sane range. Used by request bodies, query parameters and the history cursor."""

from datetime import UTC, date, datetime, timedelta, timezone
from typing import Annotated

from pydantic import AfterValidator, AwareDatetime

from app.core.errors import invalid_field
from app.core.messages import FieldError

# Outside these, a time is a bug.
EARLIEST = datetime(2000, 1, 1, tzinfo=UTC)
LATEST = datetime(2100, 1, 1, tzinfo=UTC)
# ISO 8601 offsets go to ±18:00 (the tz_offset_min CHECK).
MAX_OFFSET = timedelta(hours=18)


def instant_in_range(moment: datetime) -> bool:
    """Far-off times also overflow when the database driver converts them to UTC (a 500), so the range is
    checked before any query."""
    offset = moment.utcoffset() or timedelta()
    return EARLIEST <= moment < LATEST and abs(offset) <= MAX_OFFSET and not offset % timedelta(minutes=1)


def check_instant(moment: datetime) -> datetime:
    if not instant_in_range(moment):
        raise invalid_field(FieldError.FIELD_INVALID)
    return moment


Instant = Annotated[AwareDatetime, AfterValidator(check_instant)]


def day_in_range(day: date) -> bool:
    """Calendar days (the person's local days) in the same range, so day arithmetic never overflows."""
    return EARLIEST.date() <= day < LATEST.date()


def check_day(day: date) -> date:
    if not day_in_range(day):
        raise invalid_field(FieldError.FIELD_INVALID)
    return day


Day = Annotated[date, AfterValidator(check_day)]


def check_logged_day(day: date) -> date:
    """A day the person logged something on (a meal, water, a measurement, a photo): in range and not after
    tomorrow (UTC), which zones ahead of UTC can already be in."""
    if not day_in_range(day) or day > datetime.now(UTC).date() + timedelta(days=1):
        raise invalid_field(FieldError.FIELD_INVALID)
    return day


LoggedDay = Annotated[date, AfterValidator(check_logged_day)]


def utc_today() -> date:
    return datetime.now(UTC).date()


def check_today(day: date) -> date:
    """The person's local day now: within a day of the server's UTC day (zones run from -12 h to +14 h).
    Anything else is a bug or an attempt to read a window the plan doesn't cover."""
    if abs(day - utc_today()) > timedelta(days=1):
        raise invalid_field(FieldError.FIELD_INVALID)
    return day


Today = Annotated[date, AfterValidator(check_today)]


def offset_minutes(moment: datetime) -> int:
    return int((moment.utcoffset() or timedelta()).total_seconds() // 60)


def local_time(moment: datetime, offset_min: int) -> datetime:
    """A stored UTC time back in the offset the phone sent."""
    return moment.astimezone(timezone(timedelta(minutes=offset_min)))
