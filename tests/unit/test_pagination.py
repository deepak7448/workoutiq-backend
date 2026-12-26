import json
import uuid
from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.core.errors import AppError
from app.core.pagination import CataloguePage, CatalogueParams, KeysetParams, decode_offset, encode_offset
from app.schemas.admin import UserList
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


# --- admin lists (API.md §19 "Lists") ---


def admin_cursor(params: UserList, *place: object) -> str:
    """A cursor that names `params`' list, holding any place (what a crafted one could send)."""
    return raw_cursor(json.dumps([params.list_key(), *place]))


def test_an_admin_cursor_round_trip() -> None:
    first = UserList(sort="joined", order="desc")
    at, row_id = datetime(2026, 12, 1, tzinfo=UTC), uuid.uuid4()

    page_two = UserList(sort="joined", order="desc", cursor=first.cursor_for(at.isoformat(), str(row_id)))

    assert page_two.after(datetime) == (at, row_id)


def test_an_admin_cursor_ignores_the_page_size() -> None:
    cursor = UserList(limit=25).cursor_for(3)

    assert UserList(limit=100, cursor=cursor).offset == 3


@pytest.mark.parametrize(
    "other",
    [
        {"sort": "name"},
        {"order": "asc"},
        {"q": "asha"},
        {"plan": "free"},
    ],
)
def test_an_admin_cursor_is_only_good_for_its_own_list(other: dict[str, str]) -> None:
    cursor = UserList().cursor_for(3)

    with pytest.raises(AppError) as error:
        UserList(cursor=cursor, **other)

    assert list(error.value.fields) == ["cursor"]


@pytest.mark.parametrize(
    ("kind", "place"),
    [
        (datetime, [1, str(uuid.uuid4())]),
        (datetime, ["2026-12-01T00:00:00", str(uuid.uuid4())]),  # no offset
        (datetime, ["9999-12-31T00:00:00+00:00", str(uuid.uuid4())]),  # would overflow in the driver
        (datetime, ["2026-12-01T00:00:00+00:00", "not-a-uuid"]),
        (datetime, ["2026-12-01T00:00:00+00:00", 5]),
        (datetime, ["2026-12-01T00:00:00+00:00"]),
        (str, [None, str(uuid.uuid4())]),
        (str, [["a"], str(uuid.uuid4())]),
        (int, [True, str(uuid.uuid4())]),  # bool is an int to Python, not to the query
        (int, ["1", str(uuid.uuid4())]),
        (bool, [1, str(uuid.uuid4())]),
    ],
)
def test_a_crafted_keyset_place_is_a_cursor_error(kind: type, place: list[object]) -> None:
    params = UserList()
    crafted = UserList(cursor=admin_cursor(params, *place))

    with pytest.raises(AppError) as error:
        crafted.after(kind)

    assert list(error.value.fields) == ["cursor"]


@pytest.mark.parametrize("place", [[-1], [True], [10_000_000], ["5"], [1, 2], [1.5]])
def test_a_crafted_offset_is_a_cursor_error(place: list[object]) -> None:
    crafted = UserList(cursor=admin_cursor(UserList(), *place))

    with pytest.raises(AppError) as error:
        _ = crafted.offset

    assert list(error.value.fields) == ["cursor"]


@pytest.mark.parametrize("cursor", ["nope!", raw_cursor("[]"), raw_cursor("{}"), raw_cursor("7"), "\u0080"])
def test_a_junk_admin_cursor_is_a_cursor_error(cursor: str) -> None:
    with pytest.raises(AppError) as error:
        UserList(cursor=cursor)

    assert list(error.value.fields) == ["cursor"]
