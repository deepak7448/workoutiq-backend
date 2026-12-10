"""Times with an offset, as the phone sends them ("2026-12-08T18:30:00+05:30"), and calendar days, checked to
a sane range. Used by request bodies, query parameters and the history cursor."""

from datetime import UTC, date, datetime, timedelta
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
