"""Phase 10 contract (API.md §16, §17, §19 `config.set`, §20): data export, account deletion, the public
grievance contact and the `retention` setting, against the phone (workoutiq-mobile settings export/delete,
sync_privacy.json `export_fields`) and the admin (admin_demo.json `app_config`).

The server's own behaviour (whitelist, purge, sweeps) is tested in tests/integration/test_{export,
account_deletion,retention,meta}.py; this file checks what each client sends and reads."""

import json
import re
from pathlib import Path
from typing import Any

import pytest

from app.services.export import SERVER_ONLY
from tests.admin.helpers import app_user, staff
from tests.conftest import Api
from tests.contract.test_admin_api_contract import drift
from tests.contract.test_docs_drift import API_MD, built_routes, documented_routes, section
from tests.helpers import (
    PASSWORD,
    activity_ready,
    activity_session,
    bearer,
    coach_chat,
    day_total,
    error_code,
    login,
    register,
    sign_up,
    sync_activity,
)
from tests.integration.test_account_deletion import delete_me, run_purge
from tests.integration.test_admin_config import CONFIG, patch
from tests.integration.test_auth import suspend
from tests.integration.test_export import EXPORT, ask, build, exported, log_everything

pytestmark = pytest.mark.contract

ME = "/api/v1/me"
WORKSPACE = Path(__file__).resolve().parents[3]
SYNC_PRIVACY = json.loads((WORKSPACE / "fitzone-design" / "data" / "sync_privacy.json").read_text())
ADMIN_DEMO = WORKSPACE / "fitzone-design" / "data" / "admin_demo.json"
# The top-level groups of sync_privacy.json `export_fields` (`workouts[].id` → `workouts`).
EXPORT_HEADS = {re.split(r"[.\[]", path)[0] for path in SYNC_PRIVACY["export_fields"]}
PHONE_LIB = WORKSPACE / "workoutiq-mobile" / "lib"
SETTINGS_SRC = PHONE_LIB / "app" / "modules" / "settings"
PHONE_EXPORT = PHONE_LIB / "app" / "data" / "services" / "data_export.dart"
PHONE_ACCOUNT = SETTINGS_SRC.parents[1] / "data" / "services" / "account_service.dart"
PHONE_DELETE = (
    SETTINGS_SRC / "controllers" / "delete_account_controller.dart",
    SETTINGS_SRC / "views" / "delete_account_view.dart",
)


def schema_ref(content: dict[str, Any]) -> str:
    return str(content["application/json"]["schema"]["$ref"]).rsplit("/", 1)[-1]


# --- OpenAPI against API.md §16 ---


SECTION_16 = sorted(documented_routes(section(API_MD, "16")))


def test_section_16_lists_the_phase_10_routes() -> None:
    assert {
        ("POST", f"{ME}/export"),
        ("GET", f"{ME}/export"),
        ("GET", f"{ME}/export/{{export_id}}"),
        ("DELETE", ME),
        ("DELETE", f"{ME}/coach-chats"),
    } <= set(SECTION_16)


@pytest.mark.parametrize("route", SECTION_16, ids=[" ".join(route) for route in SECTION_16])
def test_every_section_16_route_is_built(openapi: dict[str, Any], route: tuple[str, str]) -> None:
    assert route in built_routes(openapi)


def test_export_request_needs_a_key_and_answers_202_data_export(openapi: dict[str, Any]) -> None:
    operation = openapi["paths"][f"{ME}/export"]["post"]
    [key] = [p for p in operation["parameters"] if p["name"] == "Idempotency-Key"]

    assert (key["in"], key["required"]) == ("header", True)
    assert "requestBody" not in operation  # "no body"
    assert schema_ref(operation["responses"]["202"]["content"]) == "DataExport"


def test_export_poll_answers_200_data_export(openapi: dict[str, Any]) -> None:
    operation = openapi["paths"][f"{ME}/export/{{export_id}}"]["get"]

    assert schema_ref(operation["responses"]["200"]["content"]) == "DataExport"


def test_latest_export_answers_data_export_or_null(openapi: dict[str, Any]) -> None:
    operation = openapi["paths"][f"{ME}/export"]["get"]
    answer = operation["responses"]["200"]["content"]["application/json"]["schema"]

    assert answer["anyOf"] == [{"$ref": "#/components/schemas/DataExport"}, {"type": "null"}]


def test_account_deletion_takes_the_request_and_answers_202(openapi: dict[str, Any]) -> None:
    operation = openapi["paths"][ME]["delete"]
    request = openapi["components"]["schemas"]["AccountDeletionRequest"]

    assert operation["requestBody"]["required"] is True
    assert schema_ref(operation["requestBody"]["content"]) == "AccountDeletionRequest"
    assert schema_ref(operation["responses"]["202"]["content"]) == "AccountDeletion"
    assert request["properties"]["confirm"]["const"] == "DELETE"
    assert request["additionalProperties"] is False


def test_api_md_defines_each_phase_10_object_once() -> None:
    objects = section(API_MD, "20")
    for name in ("DataExport", "AccountDeletion", "Retention", "GrievanceContact", "PublicGrievanceContact"):
        assert len(re.findall(rf"^{name} +\{{", objects, re.MULTILINE)) == 1, name


# --- export: what the phone sends and reads ---


async def test_export_replays_answer_the_first_and_refusals_use_the_one_body(api: Api) -> None:
    """IK required (a missing key is a 422 field error, not a 5xx); the same key answers the first export
    with one row; a new key while one runs is 409 `export_running`; the 4th started in 24 h is 429 with
    Retry-After."""
    headers = await sign_up(api, "asha@example.com")
    asha = bearer(headers["tokens"])

    no_key = await api.client.post(EXPORT, headers=asha)
    first = await ask(api, asha, "ik-1")
    replay = await ask(api, asha, "ik-1")
    running = await ask(api, asha, "ik-2")

    assert (no_key.status_code, error_code(no_key)) == (422, "validation_failed")
    assert first.status_code == replay.status_code == 202
    assert replay.json() == first.json()
    assert first.json()["status"] == "queued"
    assert first.json()["download_url"] is None
    assert (running.status_code, error_code(running)) == (409, "conflict")
    assert running.json()["error"]["details"] == {"reason": "export_running"}

    await build(api, first.json()["id"])
    for key in ("ik-3", "ik-4"):
        started = await ask(api, asha, key)
        assert started.status_code == 202, started.text
        await build(api, started.json()["id"])
    fourth = await ask(api, asha, "ik-5")

    assert (fourth.status_code, error_code(fourth)) == (429, "rate_limited")
    assert int(fourth.headers["Retry-After"]) > 0


async def test_a_ready_export_reads_like_data_export(api: Api) -> None:
    asha = bearer((await sign_up(api, "asha@example.com"))["tokens"])
    started = (await ask(api, asha)).json()
    await build(api, started["id"])

    ready = await api.client.get(f"{EXPORT}/{started['id']}", headers=asha)

    assert ready.status_code == 200
    assert set(ready.json()) == {"id", "status", "download_url", "expires_at", "created_at"}
    assert ready.json()["status"] == "ready"
    assert ready.json()["download_url"]
    assert ready.json()["expires_at"]


ROUTES = [
    ("POST", EXPORT),
    ("GET", f"{EXPORT}/00000000-0000-4000-8000-000000000000"),
    ("DELETE", ME),
    ("DELETE", f"{ME}/coach-chats"),
]


@pytest.mark.parametrize(("method", "path"), ROUTES, ids=[f"{m} {p}" for m, p in ROUTES])
async def test_signed_out_is_401_and_suspended_is_403(api: Api, method: str, path: str) -> None:
    """The phone maps 401 to signed out and 403 `account_suspended` to signed out (API.md §4.6)."""
    asha = bearer((await sign_up(api, "asha@example.com"))["tokens"])
    body = {"password": PASSWORD, "confirm": "DELETE"} if method == "DELETE" else None
    key = {"Idempotency-Key": "ik-1"}

    signed_out = await api.client.request(method, path, headers=key, json=body)
    await suspend(api, "asha@example.com")
    suspended = await api.client.request(method, path, headers=asha | key, json=body)

    assert (signed_out.status_code, error_code(signed_out)) == (401, "unauthenticated")
    assert (suspended.status_code, error_code(suspended)) == (403, "account_suspended")


# --- export file: its own format, every record shape as API.md §16 writes it ---

# API.md §16's block of shapes: `path  {key, key, …}` (`[]` = each item of a list); lines without braces
# (`favourites[]  exercise keys`) are values, not records.
SHAPE_LINE = re.compile(r"^(\S+)\s+\{([^}]*)\}", re.MULTILINE)
DOCUMENTED_SHAPES = {
    path: {name.strip() for name in names.split(",")}
    for path, names in SHAPE_LINE.findall(section(API_MD, "16").split("```")[1])
}
# Groups the test person has nothing in (no store purchase, no activity goal, not staff).
EMPTY_HERE = {"subscription.subscriptions[]", "subscription.events[]", "activity.goals[]", "staff_roles[]"}


def records_at(node: Any, path: str) -> list[dict[str, Any]]:
    """The records at an API.md path (`workouts[].exercises[]`) in the export; `(top-level)` is the file."""
    found = [node]
    for step in re.findall(r"[^.\[\]]+|\[\]", "" if path == "(top-level)" else path):
        if step == "[]":
            found = [item for value in found for item in value]
        else:
            found = [value[step] for value in found if value.get(step) is not None]
    return found


async def server_export(api: Api) -> dict[str, Any]:
    asha = await activity_ready(api, "asha@example.com")
    await log_everything(api, asha, "Asha")
    await sync_activity(
        api.client,
        asha,
        [day_total("2026-12-03", "steps", 8000, "count")],
        [activity_session("asha-walk", "2026-12-03T07:00:00+05:30")],
    )
    goals = await api.client.put(
        f"{ME}/goals",
        headers=asha,
        json={
            "goal": "muscle_building",
            "experience": "beginner",
            "activity_level": None,
            "days_per_week": 3,
            "workout_minutes": 45,
            "equipment_preset": "full_gym",
            "equipment_ids": ["barbell"],
            "diet_type": None,
            "diet_modifiers": [],
        },
    )
    assert goals.status_code == 200, goals.text
    document, _ = await exported(api, asha)
    return document


async def test_the_server_file_has_its_own_format_and_api_mds_record_shapes(catalog_api: Api) -> None:
    """User decision 2026-12-12: the server's file is `workoutiq-server-export`, not reshaped to the phone's
    `workoutiq-export`; API.md §16 documents every record, and each documented line matches a real export."""
    document = await server_export(catalog_api)

    assert document["format"] == "workoutiq-server-export"
    assert "'workoutiq-export'" in PHONE_EXPORT.read_text()  # the phone's file keeps its own name
    for path, keys in DOCUMENTED_SHAPES.items():
        records = records_at(document, path)
        assert records or path in EMPTY_HERE, f"{path}: nothing to check"
        for record in records:
            assert set(record) == keys, path
    top_level = {re.split(r"[.\[]", path)[0] for path in DOCUMENTED_SHAPES} - {"(top-level)"}
    assert top_level <= DOCUMENTED_SHAPES["(top-level)"]


async def test_the_export_uses_only_export_fields_names_and_what_only_the_server_holds(
    catalog_api: Api,
) -> None:
    """Every top-level group is an `export_fields` head, `export_meta`, or API.md §16's server-only list;
    the phone-only groups (counting, devices, sync state) never appear."""
    document = await server_export(catalog_api)
    phone_only = {"counting", "connected_devices"}

    assert set(document) - set(SYNC_PRIVACY["export_meta"]) - set(SERVER_ONLY) <= EXPORT_HEADS - phone_only
    assert set(document["sync"]) == {"heart_rate_to_account"}  # sync.last_synced_at etc. are the phone's
    assert "sync_status" not in document["workouts"][0]  # the phone's sync state


@drift(
    "flutter",
    "sync_privacy.json export_fields lists `coach_chats` (storage group coach_chats) but the phone's "
    "DataExport.build (data_export.dart:33) writes no `coach_chats` group",
)
def test_the_phones_export_writes_every_export_fields_group() -> None:
    source = PHONE_EXPORT.read_text()

    assert {head for head in EXPORT_HEADS if f"'{head}'" not in source} == set()


async def test_deleting_coach_chats_answers_204_with_no_body_every_time(api: Api) -> None:
    """sync_privacy.json storage group `coach_chats` → `DELETE /v1/me/coach-chats` (API.md §16)."""
    asha = bearer((await sign_up(api, "asha@example.com"))["tokens"])
    await coach_chat(api.client, asha, message="I have chest pain")

    first = await api.client.delete(f"{ME}/coach-chats", headers=asha)
    again = await api.client.delete(f"{ME}/coach-chats", headers=asha)
    listed = await api.client.get("/api/v1/ai-coach/conversations", headers=asha)

    assert (first.status_code, first.content) == (204, b"")
    assert (again.status_code, again.content) == (204, b"")
    assert listed.json()["items"] == []


def test_coach_chats_deletion_is_documented_as_204(openapi: dict[str, Any]) -> None:
    operation = openapi["paths"][f"{ME}/coach-chats"]["delete"]

    assert set(operation["responses"]) >= {"204"}
    assert "requestBody" not in operation


# --- account deletion: what the phone sends ---


async def test_the_phones_delete_closes_the_account_at_once(api: Api) -> None:
    """`{password, confirm: "DELETE"}` → 202 `{store_subscription: null}`; the old token is 401 at once (the
    phone treats it as signed out, never 404), and sign-in reads like an unknown email."""
    _, signed = await app_user(api)
    asha = bearer(signed["tokens"])
    unknown = await login(api.client, "nobody@example.com")

    deleted = await delete_me(api, asha)
    again = await delete_me(api, asha)
    signed_in = await login(api.client, "asha@example.com")

    assert (deleted.status_code, deleted.json()) == (202, {"store_subscription": None})
    assert (again.status_code, error_code(again)) == (401, "unauthenticated")
    assert (signed_in.status_code, error_code(signed_in)) == (unknown.status_code, error_code(unknown))


async def test_the_email_can_sign_up_again_after_the_purge(api: Api) -> None:
    """API.md §16 "the email can sign up again once the purge has run": a new sign-up gets a fresh code."""
    user_id, signed = await app_user(api)
    await delete_me(api, bearer(signed["tokens"]))
    await run_purge(api, user_id)
    await api.app.state.redis.flushdb()  # the first sign-up's 60 s resend cooldown isn't under test

    again = await register(api, "asha@example.com")

    assert again.status_code == 202
    assert api.outbox.sent[-1].template == "verify_email"


async def test_a_wrong_or_missing_password_is_a_password_field_error(api: Api) -> None:
    asha = bearer((await sign_up(api, "asha@example.com"))["tokens"])

    wrong = await delete_me(api, asha, password="nope-nope-nope")
    missing = await api.client.request("DELETE", ME, headers=asha, json={"confirm": "DELETE"})  # no key

    assert (wrong.status_code, wrong.json()["error"]["fields"]) == (
        422,
        {"password": {"key": "errors.password_wrong", "params": {}}},
    )
    assert missing.json()["error"]["fields"]["password"]["key"] == "errors.field_required"


def test_the_phone_deletes_with_the_password_and_ignores_store_subscription() -> None:
    """The screen asks for the password and AccountService sends it. The answer (`store_subscription`, the
    store that still bills) is dropped whole: no subscription was ever sold (DECISIONS D-24), so
    whatever it holds can't stop the phone from finishing the delete."""
    assert all("password" in file.read_text().lower() for file in PHONE_DELETE)
    service = PHONE_ACCOUNT.read_text()
    # A statement of its own: nothing is read from the answer.
    assert re.search(
        r"\n +await api\.send\(\s*'DELETE',\s*'/v1/me',\s*"
        r"body: \{'password': \?password, 'google': \?google, 'confirm': 'DELETE'\},?\s*\);\n",
        service,
    )
    assert not any("store_subscription" in file.read_text() for file in PHONE_LIB.rglob("*.dart"))


def test_the_phone_has_copy_for_each_phase_10_refusal() -> None:
    """422 fields.password `password_wrong`, the 409 reason `last_admin`. A 409 `export_running` has no line
    of its own: the phone shows the download that is already being made."""
    copy = json.loads((WORKSPACE / "fitzone-design" / "data" / "copy_states.json").read_text())

    assert copy["errors"].get("password_wrong")
    assert copy["conflict"].get("last_admin")
    assert copy["strings"].get("export_preparing")


# --- admin: config `retention` / `grievance_contact` and users.delete ---


async def test_admin_demo_app_config_matches_the_server_for_phase_10_keys(api: Api) -> None:
    """The admin's demo mode reads admin_demo.json `app_config` (re-read here, content-curator edits it)."""
    demo = json.loads(ADMIN_DEMO.read_text())["app_config"]
    body = (await api.client.get(CONFIG, headers=await staff(api))).json()

    assert demo.get("retention") == body["values"]["retention"]
    assert demo.get("grievance_contact", "missing") == body["values"]["grievance_contact"]
    assert demo.get("limits_ranges", {}).get("retention") == body["limits_ranges"]["retention"]


async def test_the_admin_sets_retention_within_its_ranges(api: Api) -> None:
    """`config.set("retention", …)`: the whole object; under a range is a field error under `retention.`."""
    headers = await staff(api)
    ranges = (await api.client.get(CONFIG, headers=headers)).json()["limits_ranges"]["retention"]
    lowest = {name: limits["min"] for name, limits in ranges.items()}

    saved = await patch(api, headers, "retention", lowest)
    refused = await patch(api, headers, "retention", lowest | {"audit_log_months": 23})
    partial = await patch(api, headers, "retention", {"audit_log_months": 24})

    assert saved.status_code == 200, saved.text
    assert saved.json()["values"]["retention"] == lowest
    assert refused.json()["error"]["fields"] == {
        "retention.audit_log_months": {"key": "errors.too_small", "params": {"min": 24}}
    }
    assert partial.status_code == 422


async def test_the_admins_users_delete_answers_204_and_ends_sign_in(api: Api) -> None:
    """AdminApi `users.delete(id, typedEmail): Promise<void>`: 204, any case; the person is signed out."""
    admin = await staff(api)
    user_id, signed = await app_user(api)

    deleted = await api.client.request(
        "DELETE", f"/api/v1/admin/users/{user_id}", headers=admin, json={"typed_email": "ASHA@example.com"}
    )

    assert (deleted.status_code, deleted.content) == (204, b"")
    assert (await api.client.get(ME, headers=bearer(signed["tokens"]))).status_code == 401
    assert (await login(api.client, "asha@example.com")).status_code == 401
