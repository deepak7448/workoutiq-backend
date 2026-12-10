import pytest

from app.core.errors import AppError
from app.core.pagination import PageRequest, decode_cursor, encode_cursor

pytestmark = pytest.mark.unit


def test_cursor_round_trip() -> None:
    assert decode_cursor(encode_cursor(150)) == 150


@pytest.mark.parametrize("cursor", ["", "nope!", encode_cursor(1)[:-1] + "@", "eDoxMA"])
def test_a_bad_cursor_is_a_field_error(cursor: str) -> None:
    with pytest.raises(AppError) as error:
        decode_cursor(cursor)

    assert list(error.value.fields) == ["cursor"]


def test_next_cursor_stops_at_the_end() -> None:
    assert PageRequest(limit=10, offset=0).next_cursor(total=25) == encode_cursor(10)
    assert PageRequest(limit=10, offset=20).next_cursor(total=25) is None
