"""The phone's heart-rate summaries and imported workouts against C5 to C9 (API.md §4.1, BUILD_PLAN 4a).

The bodies are built as the phone builds its JSON: Freezed `toJson` with `field_rename: snake`, checked
against the phone's own models (`HeartRateSummary` in demo.dart, `ImportedWorkout` in wearables.dart). The
phone has no C9 call yet; `import_payload` is what flutter-engineer's `HttpSyncApi` is asked to send (API.md
§4.2)."""

import re
import uuid
from typing import Any

import pytest

from tests.conftest import Api
from tests.contract.test_docs_drift import section
from tests.contract.test_error_bodies import assert_error
from tests.contract.test_phone_models import dart_fields, problems
from tests.contract.test_sync_contract import (
    API_MD,
    SYNC_API_DART,
    documented_outcome,
    logged_workout,
    payload,
    phone_outcome,
)
from tests.helpers import put_heart_rate, put_import, put_workout, save_heart_rate_to_account, signed_in

pytestmark = pytest.mark.contract


def heart_rate_summary(**changes: Any) -> dict[str, Any]:
    """`HeartRateSummary.toJson()`: a Bluetooth strap's has the device name, the health app's has null."""
    return {"average_bpm": 118, "max_bpm": 152, "device": "Chest strap"} | changes


def imported_workout(**changes: Any) -> dict[str, Any]:
    """`ImportedWorkout.toJson()` as WearablesService._sync makes it (wearables_service.dart)."""
    row = {
        "id": "hc-3f1c9a2e-7b4d-4e0a-9c8f-2d6b1a0e5f71",  # the health app's record id
        "platform": "health_connect",
        "type": "strength_training",
        "started_at": "2026-12-01T19:20:00+05:30",
        "duration_s": 2460,
        "recorded_by": "Fitness watch app",
        "heart_rate": heart_rate_summary(device=None),
        "note": None,
        "choice": None,
    }
    return row | changes


def import_payload(row: dict[str, Any], overlaps: str | None = None) -> dict[str, Any]:
    """C9's body from the phone's import: the record is in the path, the heart rate goes by C6, `choice` is
    sent as `duplicate_choice`, and the overlapped workout by its client_uuid (`overlapOf(i)?.clientUuid`)."""
    kept = ("type", "started_at", "duration_s", "recorded_by", "note")
    return {key: row[key] for key in kept} | {
        "duplicate_choice": row["choice"],
        "overlaps_workout_client_uuid": overlaps,
    }


def import_ref(row: dict[str, Any]) -> str:
    """C6's id for the phone's import (API.md §4.1): its platform and record id."""
    return f"{row['platform']}:{row['id']}"


def test_the_builders_match_the_phone_models() -> None:
    assert set(heart_rate_summary()) == set(dart_fields("demo.dart", "HeartRateSummary"))
    assert set(imported_workout()) == set(dart_fields("wearables.dart", "ImportedWorkout"))


@pytest.mark.parametrize("kind", ["workout", "imported"])
@pytest.mark.parametrize("device", ["Chest strap", None])
async def test_the_phones_heart_rate_summary_syncs(api: Api, kind: str, device: str | None) -> None:
    headers = await signed_in(api)
    await save_heart_rate_to_account(api.client, headers)
    ref = str(uuid.uuid4()) if kind == "workout" else import_ref(imported_workout())
    body = heart_rate_summary(device=device)

    responses = [await put_heart_rate(api.client, headers, kind, ref, body) for _ in range(2)]

    assert [response.status_code for response in responses] == [200, 200]
    assert responses[0].json() == {"kind": kind, "ref": ref, **body}
    # The phone reads it back with its own model (after a reinstall).
    assert problems("demo.dart", "HeartRateSummary", responses[0].json()) == set()


async def test_a_downloaded_workout_with_heart_rate_reads_into_the_phone_models(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    await save_heart_rate_to_account(catalog_api.client, headers)
    workout = payload(logged_workout())
    await put_workout(catalog_api.client, headers, workout)
    await put_heart_rate(catalog_api.client, headers, "workout", workout["client_uuid"], heart_rate_summary())

    stored = (
        await catalog_api.client.get(f"/api/v1/workouts/{workout['client_uuid']}", headers=headers)
    ).json()

    assert problems("demo.dart", "LoggedWorkout", stored) == set()
    assert problems("demo.dart", "HeartRateSummary", stored["heart_rate"]) == set()


async def test_the_phones_import_syncs_and_its_heart_rate_waits_for_the_switch(catalog_api: Api) -> None:
    """C9 never stores heart rate, even when the body carries one: that only goes by C6, under the switch."""
    headers = await signed_in(catalog_api)
    workout = payload(logged_workout())
    await put_workout(catalog_api.client, headers, workout)
    row = imported_workout(choice="merge", note="Felt slow")
    path = f"/api/v1/imported-workouts/{row['platform']}/{row['id']}"
    body = import_payload(row, overlaps=workout["client_uuid"]) | {"heart_rate": row["heart_rate"]}

    created = await catalog_api.client.put(path, json=body, headers=headers)
    repeated = await catalog_api.client.put(path, json=body, headers=headers)
    refused = await put_heart_rate(
        catalog_api.client, headers, "imported", import_ref(row), row["heart_rate"]
    )

    assert (created.status_code, repeated.status_code) == (201, 200), created.text
    assert created.json() == repeated.json()
    imported = created.json()
    assert (imported["source_platform"], imported["source_record_id"]) == (row["platform"], row["id"])
    assert (imported["duplicate_choice"], imported["overlaps_workout_client_uuid"]) == (
        "merge",
        workout["client_uuid"],
    )
    assert imported["heart_rate"] is None
    assert_error(refused, 422, "hr_sync_off")
    assert (await catalog_api.client.get("/api/v1/me/heart-rate", headers=headers)).json()["items"] == []


@pytest.mark.parametrize("path", ["/api/v1/me/imported-workouts", "/api/v1/me/heart-rate"])
async def test_the_deletions_repeat_as_204_with_the_deletions_own_key(api: Api, path: str) -> None:
    headers = await signed_in(api) | {"Idempotency-Key": str(uuid.uuid4())}  # SyncDeletion.id

    responses = [await api.client.delete(path, headers=headers) for _ in range(2)]

    assert [response.status_code for response in responses] == [204, 204]


def test_hr_sync_off_maps_to_the_documented_phone_outcome() -> None:
    assert phone_outcome(422) == documented_outcome("hr_sync_off")


def route_shape(method: str, path: str) -> str:
    return method + " " + re.sub(r"\{\w+\}", "{}", path)  # parameter names differ: {id} vs {client_uuid}


# API.md §4.1's rows, and the calls listed at the top of sync_api.dart (what HttpSyncApi will send).
CONTRACT_ROWS = re.findall(
    r"^\| (C\d) \|[^\n]*?\| (PUT|DELETE) `(/v1/[^`]+)`", section(API_MD, "4"), re.MULTILINE
)
PHONE_CALLS = {
    route_shape(*call) for call in re.findall(r"^//\s+(PUT|DELETE)\s+(/v1/\S+)", SYNC_API_DART, re.M)
}
NO_PHONE_CALL = {
    "C8": "sync_service.dart:274 setHrToAccount only flips the local switch, so with the server's default "
    "(off) every C6 gets 422 hr_sync_off",
    "C9": "imports, their notes and duplicate choices never reach the server",
}


def contract_row(row: str, method: str, path: str) -> Any:
    if row not in NO_PHONE_CALL:
        return pytest.param(method, path, id=row)
    reason = f"DRIFT: sync_api.dart:3 has no {row} call (API.md §4.6; flutter-engineer): {NO_PHONE_CALL[row]}"
    return pytest.param(method, path, id=row, marks=pytest.mark.xfail(strict=True, reason=reason))


@pytest.mark.parametrize(("method", "path"), [contract_row(*row) for row in CONTRACT_ROWS])
def test_the_phone_has_every_contract_call(method: str, path: str) -> None:
    assert route_shape(method, path) in PHONE_CALLS


# API.md §20: the phone maps these server names to its own; the server's `id` is not the phone's.
PHONE_NAMES = {"source_record_id": "id", "source_platform": "platform", "duplicate_choice": "choice"}


async def test_the_lists_read_back_into_the_phone_models(api: Api) -> None:
    headers = await signed_in(api)
    await save_heart_rate_to_account(api.client, headers)
    row = imported_workout(choice="keep_both", note="Felt slow")
    await put_import(api.client, headers, row["id"], import_payload(row))
    await put_heart_rate(api.client, headers, "imported", import_ref(row), row["heart_rate"])

    imports = (await api.client.get("/api/v1/imported-workouts", headers=headers)).json()["items"]
    summaries = (await api.client.get("/api/v1/me/heart-rate", headers=headers)).json()["items"]

    phone_row = {PHONE_NAMES.get(key, key): value for key, value in imports[0].items() if key != "id"}
    assert problems("wearables.dart", "ImportedWorkout", phone_row) == set()
    assert phone_row == row | {
        "heart_rate": summaries[0],
        "overlaps_workout_client_uuid": None,
    }
    assert summaries[0] == {"kind": "imported", "ref": import_ref(row), **row["heart_rate"]}
    assert problems("demo.dart", "HeartRateSummary", summaries[0]) == set()


# --- what the phone can save against the server's bounds (API.md §4.2) ---

GAP = (
    "DRIFT: the phone can keep an import with {} but C9 refuses it (API.md §4.2). "
    "Cap or skip it in the phone before sending, then delete this case (flutter-engineer)"
)
UI_CASES = [
    (
        "a note over 500 characters",
        {"note": "n" * 501},
        "imported_entry_view.dart:101 the note field has no maxLength",
    ),
    ("a duration under 1 s", {"duration_s": 0}, "wearables_service.dart:220 keeps any record longer than 0"),
    ("a duration over a day", {"duration_s": 90_000}, "wearables_service.dart:220 has no upper bound"),
    (
        "a recorded_by over 120 characters",
        {"recorded_by": "r" * 121},
        "wearables_service.dart:234 keeps the health app's source name as it is",
    ),
]


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param(
            changes, id=name, marks=pytest.mark.xfail(strict=True, reason=f"{GAP.format(name)}: {where}")
        )
        for name, changes, where in UI_CASES
    ],
)
async def test_what_the_phone_can_keep_is_accepted(api: Api, changes: dict[str, Any]) -> None:
    headers = await signed_in(api)
    row = imported_workout(**changes)

    response = await put_import(api.client, headers, row["id"], import_payload(row))

    assert response.status_code in (200, 201), response.text
