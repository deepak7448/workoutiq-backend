"""Phase 9 part 3 (API.md §19 `media.*`) against the admin: each AdminApi method's route, body and answer;
the upload refusals against what the screens (MediaSlotCard) show. The mock uploads in one call; so does an
image on the server. A video is start → PUT → complete → poll, which the admin's HTTP client must follow
(tests below)."""

import json
import re
from pathlib import Path
from typing import Any

import pytest

from app.core.messages import ErrorCode
from app.models.configuration import ConfigKey
from app.schemas.meta import CONFIG_DEFAULTS
from tests.admin.helpers import staff
from tests.admin.test_media import EXERCISE, MEDIA, any_video_passes, png, put_image, start
from tests.admin.test_media import upload as media_upload
from tests.conftest import Api
from tests.contract.test_admin_api_contract import admin_api_methods, documented_admin_routes, drift
from tests.contract.test_admin_config_contract import ADMIN_SRC
from tests.contract.test_admin_rules_contract import COPY_ADMIN as DESIGN_COPY
from tests.contract.test_docs_drift import API_MD, BACKEND, section
from tests.contract.test_error_bodies import assert_error
from tests.helpers import save_config

__all__ = ["any_video_passes"]  # a fixture used by name

pytestmark = pytest.mark.contract

# The admin shows only copy_admin.json (src/shared/copy): fitzone-design's, synced by `npm run sync`.
ADMIN_COPY = ADMIN_SRC.parent / "data" / "copy_admin.json"
SERVICES = BACKEND / "app" / "services"

# --- each method's route, body and answer ---

# AdminApi method → (its TS answer, the server's status, body fields, answer schema). An image is the body
# itself (no JSON fields).
ASSET_METHODS: dict[str, tuple[str, int, set[str], str]] = {
    "media.list": ("Page<MediaRow>", 200, set(), "AdminPage_MediaRow_"),
    "media.get": ("MediaRow", 200, set(), "MediaRow"),
    "media.upload": ("MediaRow", 200, set(), "MediaRow"),
    "media.remove": ("MediaRow", 200, set(), "MediaRow"),
    "media.summary": ("MediaSummary", 200, set(), "MediaSummary"),
}


def schema_name(schema: dict[str, Any]) -> str:
    return str(schema["$ref"]).rsplit("/", 1)[1]


def body_fields(openapi: dict[str, Any], operation: dict[str, Any]) -> set[str]:
    body = operation.get("requestBody", {"content": {}})["content"].get("application/json")
    if body is None:
        return set()
    name = schema_name(body["schema"])
    return set(openapi["components"]["schemas"][name]["properties"])


def test_the_table_has_every_asset_method() -> None:
    assert {name for name in admin_api_methods() if name.startswith("media.")} == set(ASSET_METHODS)


@pytest.mark.parametrize("name", sorted(ASSET_METHODS))
def test_each_asset_method_sends_and_reads_what_the_server_has(openapi: dict[str, Any], name: str) -> None:
    ts_answer, status, fields, answer = ASSET_METHODS[name]
    method, path = documented_admin_routes()[name]
    operation = openapi["paths"][path][method.lower()]

    assert admin_api_methods()[name] == f"Promise<{ts_answer}>"
    assert schema_name(operation["responses"][str(status)]["content"]["application/json"]["schema"]) == answer
    assert body_fields(openapi, operation) == fields


# --- upload refusals: what the server sends, what the admin can show ---

# The upload reasons only the job sets (the rest are the file checks' own codes): the uploader is no longer
# staff, the exercise was deleted, the worker gave up.
MEDIA_JOB_REASONS = {"forbidden", "not_found", "upload_failed"}


def raised_codes(*files: str) -> set[str]:
    text = "".join((SERVICES / name).read_text() for name in files)
    return {ErrorCode[name].value for name in re.findall(r"ErrorCode\.([A-Z_]+)", text)}


def documented_reasons(method: str) -> set[str]:
    """The `reason` values listed in the method's API.md §19 row (after "`rejected` with `reason`")."""
    row = next(line for line in section(API_MD, "19").splitlines() if line.startswith(f"| `{method}`"))
    return set(re.findall(r"`(\w+)`", row[row.index("`rejected` with `reason`") + 24 :]))


def test_api_md_lists_every_media_refusal() -> None:
    reasons = raised_codes("file_checks.py", "video.py") | MEDIA_JOB_REASONS

    assert reasons - documented_reasons("media.upload") == set()


NO_FILE_COPY = drift(
    "content-curator",
    "copy_admin.json errors.* has no file_type_not_allowed, file_too_large, file_unreadable, "
    "file_has_hidden_content, upload_failed (copy_states.json has them, but the admin reads only "
    "copy_admin.json)",
)


@pytest.mark.parametrize(
    "copy_file",
    [pytest.param(DESIGN_COPY, marks=NO_FILE_COPY), pytest.param(ADMIN_COPY, marks=NO_FILE_COPY)],
    ids=["design", "admin"],
)
def test_every_upload_refusal_has_admin_copy(copy_file: Path) -> None:
    """`forbidden` and `not_found` the client turns into the ApiError kinds instead."""
    errors = json.loads(copy_file.read_text())["errors"]
    refusals = raised_codes("file_checks.py", "video.py") | MEDIA_JOB_REASONS
    refusals -= {"forbidden", "not_found"}

    assert refusals - set(errors) == set()


async def test_a_refused_upload_carries_only_its_reason(edited_catalog: Api) -> None:
    """An image's is the error code; a video's is in the polled answer."""
    api = edited_catalog
    admin = await staff(api)

    image = await put_image(api, admin, b"%PDF-1.7 not an image")
    refused = await media_upload(api, admin, b"%PDF-1.7 not a video")

    assert_error(image, 422, "file_type_not_allowed")
    assert (refused["status"], refused["reason"], refused["result"]) == (
        "rejected",
        "file_type_not_allowed",
        None,
    )


async def test_start_refusals_are_fields_the_slot_can_show(edited_catalog: Api) -> None:
    """The mock throws `msg` (MediaSlotCard shows only that); the server puts the problem in `fields`
    under a generic message, so the client lifts `fields.content_type` / `fields.size` into `msg`. The
    size's `max` is in bytes (the admin's copy says MB)."""
    api = edited_catalog
    admin = await staff(api)

    image_as_video = await start(api, admin, b"x", "image/png")
    limits = CONFIG_DEFAULTS[ConfigKey.UPLOADS] | {"video_max_mb": 10}  # type: ignore[operator]
    await save_config(api, ConfigKey.UPLOADS, limits)
    video_too_big = await start(api, admin, b"x" * (10 * 2**20 + 1))

    assert set(assert_error(image_as_video, 422, "validation_failed")["fields"]) == {"content_type"}
    assert assert_error(video_too_big, 422, "validation_failed")["fields"] == {
        "size": {"key": "errors.too_large", "params": {"max": 10 * 2**20}}
    }


# --- the flow the HTTP client follows ---


async def test_an_image_is_one_request(edited_catalog: Api) -> None:
    editor = await staff(edited_catalog, "content_editor")

    row = (await put_image(edited_catalog, editor, png())).json()

    assert row["exercise_id"] == EXERCISE
    assert row["media"]["image"]["current"]["version"] == 1


@pytest.mark.usefixtures("any_video_passes")
async def test_a_video_is_start_put_complete_poll(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    data = b"a video"

    started = await start(api, editor, data)
    done = await media_upload(api, editor, data)
    row = (await api.client.get(f"{MEDIA}/{EXERCISE}", headers=editor)).json()

    assert started.status_code == 201
    upload = started.json()
    assert (upload["status"], upload["reason"], upload["result"]) == ("awaiting_upload", None, None)
    assert upload["upload_url"]
    # Both are signed into the link. A browser sets Content-Length itself from the body (fetch and XHR
    # refuse it as a header), so the client sends Content-Type and exactly `size` bytes.
    assert upload["upload_headers"] == {"Content-Type": "video/mp4", "Content-Length": str(len(data))}
    assert done["status"] == "ready"
    # The admin's answer is the MediaRow: the client reads it again after `ready`.
    assert done["result"] == {"exercise_id": EXERCISE, "kind": "video", "version": 1}
    assert row["media"]["video"]["current"]["version"] == 1


async def test_an_unknown_media_type_is_one_problem_at_content_type(edited_catalog: Api) -> None:
    admin = await staff(edited_catalog)

    svg = await start(edited_catalog, admin, b"x", "image/svg+xml")

    assert set(assert_error(svg, 422, "validation_failed")["fields"]) == {"content_type"}
