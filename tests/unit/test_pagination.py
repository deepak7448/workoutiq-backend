import uuid
from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.core.errors import AppError
from app.core.pagination import CataloguePage, CatalogueParams, KeysetParams, decode_offset, encode_offset
from tests.helpers import bookmark, raw_cursor

pytestmark = pytest.mark.unit


def test_offset_cursor_round_trip() -> None:
    assert decode_offset(encode_offset(150)) == 150
    assert CatalogueParams(limit=10, cursor=encode_offset(20)).offset == 20


@pytest.mark.parametrize(
    "cursor",
    [
        "",
        "nope!",
        encode_offset(1)[:-1] + "@",
        "eDoxMA",
        raw_cursor("o:²"),  # a digit to str.isdigit, not to int()
        raw_cursor("o:" + "9" * 30),  # would ask the database to skip 10^30 rows
        raw_cursor("o:12345678"),  # more than 7 digits
        raw_cursor("o:-1"),
        raw_cursor("o:1\x00"),
        "o:999999999999",
        "\u0080",  # non-ASCII: b64decode raises a plain ValueError (Schemathesis, phase 11)
        "a\u009f\U0005a2e6\x12\u00cfw",
    ],
)
def test_a_bad_offset_cursor_is_a_field_error(cursor: str) -> None:
    with pytest.raises(AppError) as error:
        decode_offset(cursor)

    assert list(error.value.fields) == ["cursor"]


def test_next_cursor_stops_at_the_end() -> None:
    def next_cursor(offset: int) -> str | None:
        params = CatalogueParams(limit=10, cursor=encode_offset(offset))
        return CataloguePage[int].create([1], params, total=25).next_cursor

    assert next_cursor(0) == encode_offset(10)
    assert next_cursor(20) is None


def test_a_keyset_cursor_of_time_and_id_passes() -> None:
    cursor = bookmark(datetime(2026, 12, 1, tzinfo=UTC), uuid.uuid4())

    assert KeysetParams(limit=10, cursor=cursor).to_raw_params().cursor


@pytest.mark.parametrize(
    "cursor",
    [
        "nope!",
        raw_cursor("nope"),
        raw_cursor(">i:5~i:6"),  # numbers where a time and an id go: never sent to the database
        bookmark(datetime(2026, 12, 1), uuid.uuid4()),  # no time zone
        bookmark(datetime(2026, 12, 1, tzinfo=UTC)),  # one value
        bookmark(datetime(2026, 12, 1, tzinfo=UTC), uuid.uuid4(), backwards=True),
        raw_cursor(">dt:\x00"),
        # Far-off times overflow when the driver converts them to UTC (a 500), so they never get there.
        bookmark(datetime(9999, 12, 31, 23, tzinfo=timezone(-timedelta(hours=18))), uuid.uuid4()),
        bookmark(datetime(1, 1, 1, tzinfo=timezone(timedelta(hours=18))), uuid.uuid4()),
        bookmark(datetime(2100, 1, 1, tzinfo=UTC), uuid.uuid4()),
        "\u00fcp\u0081",  # non-ASCII (Schemathesis, phase 11)
    ],
)
def test_a_bad_keyset_cursor_is_a_field_error(cursor: str) -> None:
    with pytest.raises(AppError) as error:
        KeysetParams(limit=10, cursor=cursor).to_raw_params()

    assert list(error.value.fields) == ["cursor"]
