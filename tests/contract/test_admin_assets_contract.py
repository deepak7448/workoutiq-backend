"""Phase 9 parts 3-4 (API.md §19 `media.*`, `anatomy.*`) against the admin: each AdminApi method's route,
body and answer; the 409 reasons and upload refusals against what the mock (src/shared/lib/api/mock/
api-assets.ts) and the screens (GlbUploadPanel, MediaSlotCard) show. The mock uploads in one call; the
server's flow is start → PUT → complete → poll, which the admin's HTTP client must follow (tests below)."""

import json
import re
from pathlib import Path
from typing import Any

import pytest

from app.core.config import Settings
from app.core.messages import ErrorCode
from tests.admin.helpers import staff
from tests.admin.test_anatomy import ANATOMY, fixtures
from tests.admin.test_anatomy import upload as glb_upload
from tests.admin.test_media import EXERCISE, MEDIA, png, start
from tests.admin.test_media import upload as media_upload
from tests.conftest import Api
from tests.contract.test_admin_api_contract import (
    ANATOMY_TS,
    admin_api_methods,
    documented_admin_routes,
    drift,
)
from tests.contract.test_admin_config_contract import ADMIN_SRC, ts_fields
from tests.contract.test_admin_rules_contract import COPY_ADMIN as DESIGN_COPY
from tests.contract.test_docs_drift import API_MD, BACKEND, section
from tests.contract.test_error_bodies import assert_error
from tests.glb_files import model_glb

pytestmark = pytest.mark.contract

ASSETS_MOCK = ADMIN_SRC / "lib" / "api" / "mock" / "api-assets.ts"
GLB_VIEW_TS = ADMIN_SRC.parent / "features" / "anatomy" / "lib" / "view.ts"
# The admin shows only copy_admin.json (src/shared/copy): fitzone-design's, synced by `npm run sync`.
ADMIN_COPY = ADMIN_SRC.parent / "data" / "copy_admin.json"
SERVICES = BACKEND / "app" / "services"
GLB = "model/gltf-binary"

# --- each method's route, body and answer ---

# AdminApi method → (its TS answer, the server's status, body fields, answer schema). Both uploads answer an
# Upload, which the HTTP client polls and turns into the admin's answer.
ASSET_METHODS = {
    "anatomy.models": ("Record<BodyModel, ModelState>", 200, set(), "ModelState"),
    "anatomy.manifest": ("ManifestView", 200, set(), "ManifestView"),
    "anatomy.diff": ("VersionDiff", 200, {"mapping"}, "VersionDiff"),
    "anatomy.uploadGlb": ("GlbUploadResult", 201, {"content_type", "size"}, "Upload"),
    "anatomy.saveMeshMapping": ("ModelVersion", 200, {"mapping"}, "ModelVersion"),
    "anatomy.acceptLoss": ("ModelVersion", 200, {"muscle_id"}, "ModelVersion"),
    "anatomy.publish": ("ModelState", 200, set(), "ModelState"),
    "anatomy.rollback": ("ModelState", 200, set(), "ModelState"),
    "anatomy.deleteDraft": ("ModelState", 200, set(), "ModelState"),
    "media.list": ("MediaRow[]", 200, set(), "CataloguePage_MediaRow_"),  # the client follows next_cursor
    "media.get": ("MediaRow", 200, set(), "MediaRow"),
    "media.upload": ("MediaRow", 201, {"content_type", "size"}, "Upload"),
    "media.remove": ("MediaRow", 200, set(), "MediaRow"),
}


def schema_name(schema: dict[str, Any]) -> str:
    schema = schema.get("additionalProperties", schema)  # `models` is a map by body
    return str(schema["$ref"]).rsplit("/", 1)[1]


def body_fields(openapi: dict[str, Any], operation: dict[str, Any]) -> set[str]:
    if "requestBody" not in operation:
        return set()
    name = schema_name(operation["requestBody"]["content"]["application/json"]["schema"])
    return set(openapi["components"]["schemas"][name]["properties"])


def test_the_table_has_every_asset_method() -> None:
    assert {name for name in admin_api_methods() if name.startswith(("anatomy.", "media."))} == set(
        ASSET_METHODS
    )


@pytest.mark.parametrize("name", sorted(ASSET_METHODS))
def test_each_asset_method_sends_and_reads_what_the_server_has(openapi: dict[str, Any], name: str) -> None:
    ts_answer, status, fields, answer = ASSET_METHODS[name]
    method, path = documented_admin_routes()[name]
    operation = openapi["paths"][path][method.lower()]

    assert admin_api_methods()[name] == f"Promise<{ts_answer}>"
    assert schema_name(operation["responses"][str(status)]["content"]["application/json"]["schema"]) == answer
    assert body_fields(openapi, operation) == fields


# --- 409 reasons: the server's against the mock's outcomes ---

# Server reason → the copy key the mock throws for the same refusal (api-assets.ts). The HTTP client shows
# `conflict.<reason>` (API.md §19); these are what the screens say today.
MOCK_CONFLICT_KEYS = {
    "not_editable": "anatomy.old_version_note",  # saveMeshMapping
    "not_draft": "anatomy.delete_current_blocked",  # publish, deleteDraft (acceptLoss: old_version_note)
    "needs_decision": "anatomy.publish_blocked",  # details.needs in both
    "no_previous": "anatomy.rollback_none",
    "draft_exists": None,
}


def test_api_md_lists_every_anatomy_conflict_reason() -> None:
    reasons = set(re.findall(r'conflict\("(\w+)"', (SERVICES / "anatomy_versions.py").read_text()))
    notes = section(API_MD, "19")
    listed = notes[notes.index("for 3D models") : notes.index("Field problems")]

    assert reasons == set(MOCK_CONFLICT_KEYS)
    assert {reason for reason in reasons if f"`{reason}`" not in listed} == set()


@pytest.mark.parametrize(
    "reason",
    [
        pytest.param(
            reason,
            marks=drift(
                "admin",
                "API.md §19: one draft per body (409 draft_exists). The mock's uploadGlb makes a second "
                "draft and AnatomyScreen still offers Upload while a draft waits; hide or disable it then",
            ),
        )
        if key is None
        else reason
        for reason, key in sorted(MOCK_CONFLICT_KEYS.items())
    ],
)
def test_the_mock_refuses_what_the_server_refuses(reason: str) -> None:
    key = MOCK_CONFLICT_KEYS[reason]

    assert key is not None
    assert f"key: '{key}'" in ASSETS_MOCK.read_text()


NOT_SYNCED = drift(
    "admin",
    "src/data/copy_admin.json predates fitzone-design's (20:55, 2026-12-11): run `npm run sync`",
)


@pytest.mark.parametrize(
    "copy_file", [DESIGN_COPY, pytest.param(ADMIN_COPY, marks=NOT_SYNCED)], ids=["design", "admin"]
)
def test_every_anatomy_conflict_reason_has_admin_copy(copy_file: Path) -> None:
    copy = json.loads(copy_file.read_text())["conflict"]

    assert set(MOCK_CONFLICT_KEYS) - set(copy) == set()


async def test_anatomy_conflicts_answer_in_the_one_body(edited_catalog: Api, settings: Settings) -> None:
    api = edited_catalog
    admin = await staff(api)
    await glb_upload(api, admin, model_glb(fixtures(settings)["renamed_meshes"]["mesh_names"]))  # draft v2
    male = f"{ANATOMY}/male"

    answers = {
        "draft_exists": await api.client.post(
            f"{male}/uploads", headers=admin, json={"content_type": GLB, "size": 100}
        ),
        "not_editable": await api.client.put(
            f"{male}/versions/1/mesh-mapping", headers=admin, json={"mapping": {}}
        ),
        "not_draft": await api.client.post(
            f"{male}/versions/1/accept-loss", headers=admin, json={"muscle_id": "trapezius"}
        ),
        "needs_decision": await api.client.post(f"{male}/versions/2/publish", headers=admin),
        "no_previous": await api.client.post(f"{male}/rollback", headers=admin),
    }

    for reason, response in answers.items():
        details = assert_error(response, 409, "conflict")["details"]
        assert details.pop("reason") == reason
        assert set(details) == ({"needs"} if reason == "needs_decision" else set())
    for lost in answers["needs_decision"].json()["error"]["details"]["needs"]:
        assert set(lost) == ts_fields(ANATOMY_TS, "LostMuscle")


# --- upload refusals: what the server sends, what the admin can show ---

# The upload reasons only the job sets (the rest are the file checks' own codes): the uploader is no longer
# staff, the exercise was deleted, a draft appeared meanwhile, the worker gave up. (glb.py names
# file_unreadable through file_checks' `unreadable()`.)
MEDIA_JOB_REASONS = {"forbidden", "not_found", "upload_failed"}
GLB_JOB_REASONS = {"forbidden", "duplicate_meshes", "conflict", "upload_failed", "file_unreadable"}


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


def test_api_md_lists_every_glb_refusal() -> None:
    reasons = raised_codes("glb.py") | GLB_JOB_REASONS

    assert reasons - documented_reasons("anatomy.uploadGlb") == set()


NO_FILE_COPY = drift(
    "content-curator",
    "copy_admin.json errors.* has no file_type_not_allowed, file_too_large, file_unreadable, "
    "file_has_hidden_content, upload_failed (copy_states.json has them, but the admin reads only "
    "copy_admin.json)",
)


@pytest.mark.parametrize(
    "copy_file",
    [pytest.param(DESIGN_COPY, marks=NO_FILE_COPY), pytest.param(ADMIN_COPY, marks=NOT_SYNCED)],
    ids=["design", "admin"],
)
def test_every_upload_refusal_and_mesh_problem_has_admin_copy(copy_file: Path) -> None:
    """`forbidden`, `not_found` and `conflict` the client turns into the ApiError kinds instead."""
    errors = json.loads(copy_file.read_text())["errors"]
    refusals = raised_codes("file_checks.py", "video.py", "glb.py") | GLB_JOB_REASONS | MEDIA_JOB_REASONS
    refusals -= {"forbidden", "not_found", "conflict"}
    mesh_problems = {"mesh_not_in_manifest", "mesh_already_used"}

    assert (refusals | mesh_problems) - set(errors) == set()


@drift(
    "admin",
    "a refused GLB without a result (file_unreadable, file_has_hidden_content, upload_failed, forbidden, "
    "conflict) can only become GlbUploadResult {ok: false}: it has wrongType / tooBig / duplicates, and "
    "glbResultView never shows `message`, so the panel says the upload failed but not why",
)
def test_the_glb_result_shows_any_refusal_reason() -> None:
    assert "r.message" in GLB_VIEW_TS.read_text()


async def test_a_refused_upload_carries_only_its_reason(edited_catalog: Api) -> None:
    """Only duplicate meshes come with a result: for the rest the HTTP client builds the admin's answer
    from `reason` (file_type_not_allowed → wrongType, file_too_large → tooBig)."""
    api = edited_catalog
    admin = await staff(api)

    image = await media_upload(api, admin, "image", b"%PDF-1.7 not an image")
    model = await glb_upload(api, admin, b"PK\x03\x04" + b"\0" * 40)

    for refused in (image, model):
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

    video_as_image = await start(api, admin, "image", b"x", "video/mp4")
    glb_too_big = await api.client.post(
        f"{ANATOMY}/female/uploads", headers=admin, json={"content_type": GLB, "size": 25 * 2**20 + 1}
    )

    assert set(assert_error(video_as_image, 422, "validation_failed")["fields"]) == {"content_type"}
    assert assert_error(glb_too_big, 422, "validation_failed")["fields"] == {
        "size": {"key": "errors.too_large", "params": {"max": 25 * 2**20}}
    }


# --- the flow the HTTP client follows ---


async def test_an_upload_is_start_put_complete_poll(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    data = png()

    started = await start(api, editor, "image", data, "image/png")
    done = await media_upload(api, editor, "image", data)
    row = (await api.client.get(f"{MEDIA}/{EXERCISE}", headers=editor)).json()

    assert started.status_code == 201
    upload = started.json()
    assert (upload["status"], upload["reason"], upload["result"]) == ("awaiting_upload", None, None)
    assert upload["upload_url"]
    # Both are signed into the link. A browser sets Content-Length itself from the body (fetch and XHR
    # refuse it as a header), so the client sends Content-Type and exactly `size` bytes.
    assert upload["upload_headers"] == {"Content-Type": "image/png", "Content-Length": str(len(data))}
    assert done["status"] == "ready"
    # The admin's answer is the MediaRow: the client reads it again after `ready`.
    assert done["result"] == {"exercise_id": EXERCISE, "kind": "image", "version": 1}
    assert row["media"]["image"]["current"]["version"] == 1


async def test_the_live_manifest_is_the_one_the_mock_shows(catalog_api: Api, settings: Settings) -> None:
    """The mock builds manifest rows from anatomy_manifest.json and the live mapping (api-assets.ts)."""
    api = catalog_api
    support = await staff(api, "support")
    models = (await api.client.get(f"{ANATOMY}/models", headers=support)).json()

    for model in json.loads((settings.seed_data_dir / "anatomy_manifest.json").read_text())["models"]:
        body, version = model["body"], model["version"]
        live = next(v for v in models[body]["versions"] if v["status"] == "current")
        owner = {name: muscle for muscle, names in live["mapping"].items() for name in names}
        view = (await api.client.get(f"{ANATOMY}/{body}/versions/{version}/manifest", headers=support)).json()

        assert live["version"] == version
        assert view["rows"] == [
            {
                "mesh_name": item["mesh_name"],
                "structure_id": item["structure_id"],
                "side": item["side"],
                "mapped_to": owner.get(item["mesh_name"]),
                "layer": item["layer"],
            }
            for item in model["structures"]
        ]


async def test_an_unknown_media_type_is_one_problem_at_content_type(edited_catalog: Api) -> None:
    admin = await staff(edited_catalog)

    svg = await start(edited_catalog, admin, "image", b"x", "image/svg+xml")

    assert set(assert_error(svg, 422, "validation_failed")["fields"]) == {"content_type"}
