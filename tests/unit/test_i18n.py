"""Accept-Language → en / hi, and per-field Hindi with English fallback (ARCHITECTURE §14)."""

from types import SimpleNamespace

import pytest

from app.core.i18n import language, localized

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, "en"),
        ("", "en"),
        ("hi", "hi"),
        ("hi-IN", "hi"),
        ("HI-in", "hi"),
        ("hi-IN,hi;q=0.9,en;q=0.8", "hi"),
        ("en-US,hi;q=0.5", "en"),
        ("en;q=0.4,hi;q=0.6", "hi"),
        ("fr-FR,de;q=0.9", "en"),
        ("fr,hi;q=0.3", "hi"),
        ("hi;q=nonsense", "en"),
        ("fr", "en"),
        ("hi;q=0", "en"),
        ("*", "en"),
        (";;,,=q", "en"),  # garbage
        ("hi-\x00", "hi"),
    ],
)
def test_language(header: str | None, expected: str) -> None:
    assert language(header) == expected


def test_localized_falls_back_per_field() -> None:
    row = SimpleNamespace(name="Plank", description="Hold it.", i18n={"hi": {"name": "प्लैंक"}})

    assert localized(row, "hi", "name", "description") == {"name": "प्लैंक", "description": "Hold it."}
    assert localized(row, "en", "name") == {"name": "Plank"}
