"""Which callers get the catalogue gzipped (RFC 9110 §12.5.3)."""

import pytest

from app.api.caching import accepts_gzip


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("gzip", True),
        ("br, GZIP;q=0.5", True),
        ("gzip; q=1.0, identity", True),
        ("", False),
        ("identity", False),
        ("x-gzip-like", False),
        ("gzip;q=0", False),
        ("gzip; Q=0.000, identity", False),
        ("gzip;q=junk", False),
    ],
)
def test_gzip_is_sent_only_when_the_caller_accepts_it(header: str, expected: bool) -> None:
    assert accepts_gzip(header) is expected
