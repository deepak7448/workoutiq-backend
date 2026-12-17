"""The admin API's answers (API.md §19, §2) against what the admin is coded for: its mock
(workoutiq-admin src/shared/lib/api/mock/api-people.ts, api-content.ts) and its form types
(src/shared/lib/domain/content.ts). Where the server and the mock disagree, the test asserts the mock's
outcome and is marked xfail with the side that must change; delete a case once the admin adopts it."""

import json
import re
import uuid
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

import pytest
from httpx import Response

from tests.admin.helpers import app_user, staff
from tests.admin.test_catalogue import exercise_body, featured_body, food_body, program_body
from tests.conftest import Api
from tests.contract.test_admin_api_contract import drift
from tests.contract.test_docs_drift import API_MD, BACKEND, section
from tests.contract.test_error_bodies import assert_error
from tests.helpers import bearer

pytestmark = pytest.mark.contract

ADMIN = "/api/v1/admin"
COPY_ADMIN = BACKEND.parent / "fitzone-design" / "data" / "copy_admin.json"


def reason(response: Response) -> str:
    return str(assert_error(response, 409, "conflict")["details"]["reason"])


def fields(response: Response) -> set[str]:
    return set(assert_error(response, 422, "validation_failed")["fields"])


# --- the one error body on admin routes (API.md §2) ---


async def test_admin_errors_use_the_one_body(edited_catalog: Api) -> None:
    api = edited_catalog
    admin = await staff(api)
    support = await staff(api, "support")
    no_csrf = {"Cookie": admin["Cookie"]}

    assert_error(await api.client.get(f"{ADMIN}/users"), 401, "unauthenticated")
    assert_error(await api.client.post(f"{ADMIN}/exercises", headers=support, json={}), 403, "forbidden")
    assert_error(
        await api.client.post(f"{ADMIN}/exercises", headers=no_csrf, json=exercise_body()), 403, "csrf_failed"
    )
    assert_error(await api.client.get(f"{ADMIN}/exercises/no_such", headers=admin), 404, "not_found")
    assert reason(await api.client.delete(f"{ADMIN}/muscle-groups/chest", headers=admin)) == "builtin_group"
    assert fields(
        await api.client.post(f"{ADMIN}/exercises", headers=admin, json=exercise_body(name=""))
    ) == {"name"}


def server_reasons() -> set[str]:
    services = (BACKEND / "app" / "services" / "admin").glob("*.py")
    found = set()
    for source in (path.read_text() for path in services):
        found |= set(re.findall(r'conflict\("(\w+)"', source)) | set(re.findall(r'reason="(\w+)"', source))
    return found


def test_api_md_lists_every_conflict_reason() -> None:
    notes = section(API_MD, "19")
    listed = set(
        re.findall(r"`(\w+)`", notes[notes.index("`details.reason`") : notes.index("Field problems")])
    )

    assert server_reasons() <= listed


def test_every_conflict_reason_has_admin_copy() -> None:
    copy = json.loads(COPY_ADMIN.read_text())["conflict"]

    assert server_reasons() - set(copy) == set()


# --- people: the mock's outcomes (api-people.ts) ---


async def test_user_rules_match_the_mock(api: Api) -> None:
    admin = await staff(api)
    support = await staff(api, "support")
    me = (await api.client.get("/api/v1/me", headers=admin)).json()["id"]
    support_id = (await api.client.get("/api/v1/me", headers=support)).json()["id"]
    user_id, _ = await app_user(api)

    own_status = await api.client.patch(
        f"{ADMIN}/users/{me}/status", headers=admin, json={"status": "suspended"}
    )
    staff_by_support = await api.client.patch(
        f"{ADMIN}/users/{me}/status", headers=support, json={"status": "suspended"}
    )
    delete_self = await api.client.request(
        "DELETE", f"{ADMIN}/users/{me}", headers=admin, json={"typed_email": "x"}
    )
    delete_staff = await api.client.request(
        "DELETE", f"{ADMIN}/users/{support_id}", headers=admin, json={"typed_email": "support@example.com"}
    )
    bad_status = await api.client.patch(
        f"{ADMIN}/users/{user_id}/status", headers=admin, json={"status": "gone"}
    )

    assert reason(own_status) == "self"
    assert_error(staff_by_support, 403, "forbidden")
    assert reason(delete_self) == "self"
    assert reason(delete_staff) == "staff"
    assert fields(bad_status) == {"status"}


@drift(
    "admin", "the mock and DeleteUserDialog read fields.email; the server names the body field typed_email"
)
async def test_a_wrong_typed_email_is_a_field_error_on_email(api: Api) -> None:
    admin = await staff(api)
    user_id, _ = await app_user(api)

    response = await api.client.request(
        "DELETE", f"{ADMIN}/users/{user_id}", headers=admin, json={"typed_email": "someone@example.com"}
    )

    assert fields(response) == {"email"}


async def test_report_rules_match_the_mock(api: Api) -> None:
    _, body = await app_user(api)
    phone = bearer(body["tokens"]) | {"Idempotency-Key": "k1"}
    report = {"type": "bug", "description": "The timer froze.", "platform": "android", "app_version": "1.4.0"}
    report_id = (await api.client.post("/api/v1/reports", json=report, headers=phone)).json()["id"]
    support = await staff(api, "support")
    url = f"{ADMIN}/reports/{report_id}"

    no_note = await api.client.patch(
        f"{url}/status", headers=support, json={"status": "resolved", "note": " "}
    )
    review = await api.client.patch(
        f"{url}/status", headers=support, json={"status": "in_review", "note": ""}
    )
    noted = await api.client.put(f"{url}/note", headers=support, json={"note": "Checking."})
    resolved = await api.client.patch(
        f"{url}/status", headers=support, json={"status": "resolved", "note": ""}
    )

    assert fields(no_note) == {"note"}
    assert review.json()["assigned_to"] == (await api.client.get("/api/v1/me", headers=support)).json()["id"]
    assert noted.json()["note"] == "Checking."
    assert resolved.json()["status"] == "resolved"  # a note saved before is enough


# --- catalogue: the mock's outcomes (api-content.ts) ---


async def feature(api: Api, headers: dict[str, str], slot: str, item_id: str) -> None:
    """A scheduled entry (far ahead, so it never meets the seed's own): it blocks like a live one."""
    body = featured_body(slot=slot, item_id=item_id, start="2099-01-01", end="2099-01-07")
    response = await api.client.post(f"{ADMIN}/featured", headers=headers, json=body)
    assert response.status_code == 201, response.text


async def test_exercise_rules_match_the_mock(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    await api.client.post(f"{ADMIN}/exercises", headers=editor, json=exercise_body())
    await feature(api, editor, "explore_exercise", "flat_bench_press")

    no_mapping = await api.client.post(f"{ADMIN}/exercises/cable_fly_low/publish", headers=editor)
    incomplete = await api.client.post(
        f"{ADMIN}/exercises", headers=editor, json=exercise_body(name="Half", slug="half", description="")
    )
    await api.client.put(
        f"{ADMIN}/mapping/cable_fly_low", headers=editor, json={"primary": [], "secondary": []}
    )
    featured_off = await api.client.post(f"{ADMIN}/exercises/flat_bench_press/unpublish", headers=editor)
    in_program_off = await api.client.post(f"{ADMIN}/exercises/barbell_squat/unpublish", headers=editor)
    in_program_gone = await api.client.delete(f"{ADMIN}/exercises/barbell_squat", headers=editor)
    taken = await api.client.post(f"{ADMIN}/exercises", headers=editor, json=exercise_body(slug="other"))

    assert reason(no_mapping) == "no_primary_muscle"
    assert incomplete.status_code == 201  # a draft may be incomplete
    assert reason(featured_off) == "featured"
    assert reason(in_program_off) == "published_programs"
    assert reason(in_program_gone) == "in_use"
    assert fields(taken) == {"name"}
    assert assert_error(taken, 422, "validation_failed")["fields"]["name"]["key"] == "errors.already_used"


async def test_a_draft_needs_its_difficulty_and_type(edited_catalog: Api) -> None:
    """User decision 2026-12-11: the columns are never empty, so a draft needs them too; the admin's copy
    (exercises.draft_required_note) changes, not the server."""
    editor = await staff(edited_catalog, "content_editor")
    draft = exercise_body(difficulty="", exercise_type="")

    response = await edited_catalog.client.post(f"{ADMIN}/exercises", headers=editor, json=draft)

    assert fields(response) == {"difficulty", "exercise_type"}


async def test_conflicts_carry_what_blocks_them(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    await feature(api, editor, "explore_exercise", "flat_bench_press")

    featured_off = await api.client.post(f"{ADMIN}/exercises/flat_bench_press/unpublish", headers=editor)
    in_program_off = await api.client.post(f"{ADMIN}/exercises/barbell_squat/unpublish", headers=editor)

    assert {"slot", "start", "end"} <= set(featured_off.json()["error"]["details"]["featured"])
    assert {"id": "full_body_3day", "name": "Full body, 3 days"} in in_program_off.json()["error"]["details"][
        "programs"
    ]
    assert reason(featured_off) == "featured"  # the reason stays


async def test_muscle_and_mapping_rules_match_the_mock(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    muscle = (await api.client.get(f"{ADMIN}/muscles/teres_major", headers=editor)).json()
    edit = {key: muscle[key] or "" for key in ("display_name", "common_name", "location", "primary_function")}
    edit |= {"secondary_function": muscle["secondary_function"] or "", "related": muscle["related"]}
    group = await api.client.post(
        f"{ADMIN}/muscle-groups", headers=editor, json={"name": "Grip", "order": 99}
    )
    group_id = group.json()["id"]
    await api.client.put(f"{ADMIN}/muscles/teres_major", headers=editor, json=edit | {"group": group_id})

    taken = await api.client.post(f"{ADMIN}/muscle-groups", headers=editor, json={"name": "grip", "order": 1})
    not_empty = await api.client.delete(f"{ADMIN}/muscle-groups/{group_id}", headers=editor)
    builtin = await api.client.delete(f"{ADMIN}/muscle-groups/chest", headers=editor)
    unknown_group = await api.client.put(
        f"{ADMIN}/muscles/teres_major", headers=editor, json=edit | {"group": "no_such"}
    )
    mapping = f"{ADMIN}/mapping/flat_bench_press"
    no_primary = await api.client.put(
        mapping, headers=editor, json={"primary": [], "secondary": ["triceps_long_head"]}
    )
    both = await api.client.put(
        mapping, headers=editor, json={"primary": ["triceps_long_head"], "secondary": ["triceps_long_head"]}
    )
    unknown = await api.client.put(mapping, headers=editor, json={"primary": ["no_such"], "secondary": []})

    assert group.status_code == 201
    assert group.json()["custom"] is True
    assert fields(taken) == {"name"}
    assert reason(not_empty) == "group_not_empty"
    assert reason(builtin) == "builtin_group"
    assert fields(unknown_group) == {"group"}
    assert fields(no_primary) == {"primary"}
    assert fields(both) == {"secondary"}
    assert fields(unknown) == {"primary"}


async def test_program_rules_match_the_mock(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    await api.client.post(f"{ADMIN}/exercises", headers=editor, json=exercise_body())
    routine = program_body()["routines"][0]
    unknown_row = routine | {
        "id": "unknown_r1",
        "exercises": [{"exercise_id": "no_such", "sets": 3, "reps": "8", "rest_s": 60}],
    }
    draft_row = routine | {
        "exercises": [{"exercise_id": "cable_fly_low", "sets": 3, "reps": "8", "rest_s": 60}]
    }
    await api.client.post(f"{ADMIN}/programs", headers=editor, json=program_body(routines=[draft_row]))
    await feature(api, editor, "home_program", "full_body_3day")

    unknown_days = [{"day": "mon", "routine_id": "unknown_r1"}, {"day": "thu", "routine_id": "unknown_r1"}]
    unknown = await api.client.post(
        f"{ADMIN}/programs", headers=editor, json=program_body(routines=[unknown_row], schedule=unknown_days)
    )
    draft = await api.client.post(f"{ADMIN}/programs/two_day_starter/publish", headers=editor)
    featured_off = await api.client.post(f"{ADMIN}/programs/full_body_3day/unpublish", headers=editor)
    featured_gone = await api.client.delete(f"{ADMIN}/programs/full_body_3day", headers=editor)

    assert fields(unknown) == {"routines[0].exercises[0].exercise_id"}
    assert reason(draft) == "draft_exercise"
    assert reason(featured_off) == "featured"
    assert reason(featured_gone) == "featured"


async def test_a_program_no_one_follows_is_deleted(edited_catalog: Api) -> None:
    """The mock deletes any program that isn't featured."""
    api = edited_catalog
    editor = await staff(api, "content_editor")
    await api.client.post(f"{ADMIN}/programs", headers=editor, json=program_body())

    new = await api.client.delete(f"{ADMIN}/programs/two_day_starter", headers=editor)
    seeded = await api.client.delete(f"{ADMIN}/programs/full_body_3day", headers=editor)

    assert new.status_code == 204, new.text
    assert seeded.status_code == 204, seeded.text


async def test_food_rules_match_the_mock(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    await feature(api, editor, "nutrition_food", "roti")

    taken = await api.client.post(
        f"{ADMIN}/foods", headers=editor, json=food_body(display_name="roti (WHOLE wheat)")
    )
    macros = await api.client.post(f"{ADMIN}/foods", headers=editor, json=food_body(protein_g=60, carbs_g=60))
    grams = await api.client.post(
        f"{ADMIN}/foods", headers=editor, json=food_body(portions=[{"label": "a lot", "grams": 5000}])
    )
    featured_gone = await api.client.delete(f"{ADMIN}/foods/roti", headers=editor)

    assert fields(taken) == {"display_name"}
    assert fields(macros) == {"macros"}
    assert fields(grams) == {"portions[0].grams"}
    assert reason(featured_gone) == "featured"


async def test_featured_rules_match_the_mock(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    first = await api.client.post(f"{ADMIN}/featured", headers=editor, json=featured_body())
    removed = await api.client.delete(f"{ADMIN}/featured/{first.json()['id']}", headers=editor)
    await api.client.post(f"{ADMIN}/featured", headers=editor, json=featured_body())
    entry = removed.json()

    backwards = await api.client.post(
        f"{ADMIN}/featured", headers=editor, json=featured_body(start=str(date.today() + timedelta(days=40)))
    )
    clash = await api.client.post(
        f"{ADMIN}/featured/{entry['id']}/restore",
        headers=editor,
        json={k: entry[k] for k in entry if k != "id"},
    )

    assert first.status_code == 201
    assert removed.status_code == 200
    assert entry["item_id"] == "flat_bench_press"  # the removed entry, for Undo
    assert fields(backwards) == {"end"}
    assert reason(clash) == "undo_clash"


@drift(
    "admin",
    "API.md §19: an overlap is 409 `overlap` (details.clash) and the item is `item_id`; the mock and "
    "ScheduleDialog expect 422 fields.start (featured.validation.overlap) and fields.item",
)
async def test_featured_problems_are_the_fields_the_dialog_shows(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    await api.client.post(f"{ADMIN}/featured", headers=editor, json=featured_body())
    await api.client.post(f"{ADMIN}/exercises", headers=editor, json=exercise_body())

    overlap = await api.client.post(f"{ADMIN}/featured", headers=editor, json=featured_body())
    draft = await api.client.post(
        f"{ADMIN}/featured", headers=editor, json=featured_body(item_id="cable_fly_low", start="2099-01-01")
    )

    assert fields(overlap) == {"start"}
    assert fields(draft) == {"item"}


# --- request bodies exactly as the admin's types build them ---


async def test_a_program_saves_as_the_admin_holds_it(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    held = (await api.client.get(f"{ADMIN}/programs/full_body_3day", headers=editor)).json()
    body = {key: value for key, value in held.items() if key not in ("id", "status")}

    response = await api.client.put(f"{ADMIN}/programs/full_body_3day", headers=editor, json=body)

    assert response.status_code == 200, response.text


async def test_restore_takes_the_removed_entry_as_it_is(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    entry = (await api.client.post(f"{ADMIN}/featured", headers=editor, json=featured_body())).json()
    await api.client.delete(f"{ADMIN}/featured/{entry['id']}", headers=editor)

    response = await api.client.post(f"{ADMIN}/featured/{entry['id']}/restore", headers=editor, json=entry)

    assert response.status_code == 201, response.text


async def test_schema_and_rule_errors_use_one_path_style(catalog_api: Api) -> None:
    """API.md §2: `routines[0].exercises[1].sets` everywhere, from the schema and from the service's rules."""
    editor = await staff(catalog_api, "content_editor")
    routine = program_body()["routines"][0]
    by_schema = routine | {"exercises": [routine["exercises"][0] | {"sets": "three"}]}
    by_rule = routine | {"exercises": [routine["exercises"][0] | {"sets": 11}]}

    schema = await catalog_api.client.post(
        f"{ADMIN}/programs", headers=editor, json=program_body(routines=[by_schema])
    )
    rule = await catalog_api.client.post(
        f"{ADMIN}/programs", headers=editor, json=program_body(routines=[by_rule])
    )

    assert fields(schema) == {"routines[0].exercises[0].sets"}
    assert fields(rule) == {"routines[0].exercises[0].sets"}


def exercise_input(item: dict[str, Any]) -> dict[str, Any]:
    """content.ts exerciseToInput: the item minus what the server owns."""
    owned = {"id", "status", "updated", "updated_by", "thumbnail", "media", "media_status"}
    return {key: value for key, value in item.items() if key not in owned} | {
        "unlisted_equipment": item["unlisted_equipment"] or ""
    }


def food_input(item: dict[str, Any]) -> dict[str, Any]:
    """The admin's FoodInput from a Food (FoodForm): per_100g flattened, server-only fields left out."""
    portions = [{key: value for key, value in p.items() if value is not None} for p in item["portions"]]
    names = ("display_name", "category", "state", "diet_tags", "source")
    body: dict[str, Any] = {key: item[key] for key in names} | item["per_100g"]
    return body | {"hindi_name": item["hindi_name"] or "", "portions": portions}


def muscle_input(item: dict[str, Any]) -> dict[str, Any]:
    names = ("display_name", "common_name", "group", "location", "primary_function", "related")
    return {key: item[key] for key in names} | {"secondary_function": item["secondary_function"] or ""}


async def resave_all(
    api: Api, kind: str, to_input: Callable[[dict[str, Any]], dict[str, Any]], email: str
) -> dict[str, str]:
    """Opens every seed item of a kind and saves it unchanged, as an editor pressing Save: {id: error}."""
    editor = await staff(api, "content_editor", email)
    items = (await api.client.get(f"{ADMIN}/{kind}", headers=editor, params={"limit": 500})).json()["items"]
    refused = {}
    for n, item in enumerate(items):
        if n and n % 100 == 0:  # the admin limit is 120 / min per person
            editor = await staff(api, "content_editor", f"{n}-{email}")
        response = await api.client.put(f"{ADMIN}/{kind}/{item['id']}", headers=editor, json=to_input(item))
        if response.status_code != 200:
            refused[item["id"]] = response.text[:200]
    return refused


async def test_every_seed_exercise_and_muscle_saves_unchanged(edited_catalog: Api) -> None:
    api = edited_catalog

    assert await resave_all(api, "exercises", exercise_input, "ex@example.com") == {}
    assert await resave_all(api, "muscles", muscle_input, "mu@example.com") == {}


async def test_every_seed_food_saves_unchanged(edited_catalog: Api) -> None:
    assert await resave_all(edited_catalog, "foods", food_input, "fo@example.com") == {}


# --- POST /v1/reports, the app side (API.md §18; the phone has no report screen yet, D-18) ---


async def test_reports_answer_the_phone_statuses(catalog_api: Api) -> None:
    api = catalog_api
    user_id, body = await app_user(api)
    phone = bearer(body["tokens"])
    report = {
        "type": "content_error",
        "target_type": "exercise",
        "target_id": "flat_bench_press",
        "description": "The grip is unclear.",
        "platform": "ios",
        "app_version": "1.4.0",
    }

    first = await api.client.post("/api/v1/reports", json=report, headers=phone | {"Idempotency-Key": "r1"})
    replay = await api.client.post("/api/v1/reports", json=report, headers=phone | {"Idempotency-Key": "r1"})
    no_key = await api.client.post("/api/v1/reports", json=report, headers=phone)
    signed_out = await api.client.post("/api/v1/reports", json=report, headers={"Idempotency-Key": "r2"})
    too_big = await api.client.post(
        "/api/v1/reports",
        content=json.dumps(report | {"description": "x" * 1_100_000}),
        headers=phone | {"Idempotency-Key": "r3", "Content-Type": "application/json"},
    )
    unknown_item = await api.client.post(
        "/api/v1/reports", json=report | {"target_id": "no_such"}, headers=phone | {"Idempotency-Key": "r4"}
    )

    assert first.status_code == 201
    assert set(first.json()) == {"id"}
    assert replay.json() == first.json()
    assert fields(no_key) == {"Idempotency-Key"}
    assert_error(signed_out, 401, "unauthenticated")
    assert_error(too_big, 413, "payload_too_large")
    assert fields(unknown_item) == {"target_id"}
    admin = await staff(api, "support")
    listed = (await api.client.get(f"{ADMIN}/reports", headers=admin)).json()
    assert listed["total"] == 1
    exercise = (await api.client.get(f"{ADMIN}/exercises/flat_bench_press", headers=admin)).json()
    assert listed["items"][0]["about"] == {
        "type": "exercise",
        "id": "flat_bench_press",
        "name": exercise["name"],
    }
    assert uuid.UUID(listed["items"][0]["reporter_id"]) == user_id
