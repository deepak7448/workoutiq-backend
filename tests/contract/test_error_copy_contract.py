"""Every error the phone can get has its own words in copy_states.json, English and Hindi (user, 2026-12-18:
"all error messages meaningful"). Without them the app falls back to "Something went wrong on our side",
which is wrong for a refusal."""

import json
from pathlib import Path

import pytest

from app.core.messages import ErrorCode, FieldError

DATA = Path(__file__).resolve().parents[3] / "fitzone-design" / "data"

# Only the admin site gets these: its own copy (copy_admin.json) words them.
ADMIN_ONLY = {
    ErrorCode.CSRF_FAILED,
    ErrorCode.NOT_STAFF,
    ErrorCode.VIDEO_TOO_LONG,
    ErrorCode.VIDEO_UPLOADS_OFF,
}


@pytest.mark.parametrize("doc", ["copy_states.json", "i18n/hi_IN/copy_states.json"])
def test_every_phone_error_has_its_own_words(doc: str) -> None:
    worded = json.loads((DATA / doc).read_text())["errors"]
    needed = {code.value for code in ErrorCode if code not in ADMIN_ONLY} | {key.value for key in FieldError}

    assert sorted(needed - worded.keys()) == []
