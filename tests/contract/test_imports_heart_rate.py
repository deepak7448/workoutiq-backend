"""The phone's heart-rate summaries and imported workouts against C5 to C9 (API.md §4.1, BUILD_PLAN 4a).

The bodies are built as the phone builds its JSON: Freezed `toJson` with `field_rename: snake`, checked
against the phone's own models (`HeartRateSummary` in person.dart, `ImportedWorkout` in wearables.dart). The
requests its sync really sends are in test_phone_sync.py."""

import re
import uuid
from typing import Any

import pytest

from tests.conftest import Api
from tests.contract.phone_sync import phone_sends
from tests.contract.test_docs_drift import section
from tests.contract.test_error_bodies import assert_error
from tests.contract.test_phone_models import dart_fields, problems
from tests.contract.test_sync_contract import (
    API_MD,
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
    assert set(heart_rate_summary()) == set(dart_fields("person.dart", "HeartRateSummary"))
    # account_id stays on the phone: the account's row, when another phone saved this workout first.
    phone_fields = set(dart_fields("wearables.dart", "ImportedWorkout")) - {"account_id"}
    assert set(imported_workout()) == phone_fields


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
    assert problems("person.dart", "HeartRateSummary", responses[0].json()) == set()


async def test_a_downloaded_workout_with_heart_rate_reads_into_the_phone_models(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    await save_heart_rate_to_account(catalog_api.client, headers)
    workout = payload(logged_workout())
    await put_workout(catalog_api.client, headers, workout)
    await put_heart_rate(catalog_api.client, headers, "workout", workout["client_uuid"], heart_rate_summary())

    stored = (
        await catalog_api.client.get(f"/api/v1/workouts/{workout['client_uuid']}", headers=headers)
    ).json()

    assert problems("person.dart", "LoggedWorkout", stored) == set()
    assert problems("person.dart", "HeartRateSummary", stored["heart_rate"]) == set()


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


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/me/imported-workouts",
        "/api/v1/me/heart-rate",
        "/api/v1/imported-workouts/health_connect/3f1c",
        "/api/v1/heart-rate/imported/health_connect:3f1c",
    ],
)
async def test_the_deletions_repeat_as_204_with_the_deletions_own_key(api: Api, path: str) -> None:
    headers = await signed_in(api) | {"Idempotency-Key": str(uuid.uuid4())}  # SyncDeletion.id

    responses = [await api.client.delete(path, headers=headers) for _ in range(2)]

    assert [response.status_code for response in responses] == [204, 204]


async def test_a_restored_page_of_whole_workouts_reads_into_the_phone_models(catalog_api: Api) -> None:
    """`GET /v1/workouts?include=sets` after a log-in on an empty phone."""
    headers = await signed_in(catalog_api)
    await save_heart_rate_to_account(catalog_api.client, headers)
    workout = payload(logged_workout())
    sent = await put_workout(catalog_api.client, headers, workout)
    await put_heart_rate(catalog_api.client, headers, "workout", workout["client_uuid"], heart_rate_summary())

    page = (await catalog_api.client.get("/api/v1/workouts?include=sets", headers=headers)).json()

    assert set(page) == {"items", "next_cursor"}
    (stored,) = page["items"]
    assert stored == sent.json() | {"heart_rate": stored["heart_rate"]}
    assert problems("person.dart", "LoggedWorkout", stored) == set()
    assert problems("person.dart", "HeartRateSummary", stored["heart_rate"]) == set()


def test_hr_sync_off_maps_to_the_documented_phone_outcome() -> None:
    assert phone_outcome(422, "hr_sync_off") == documented_outcome("hr_sync_off")


CONTRACT_ROWS = {
    row: (method, path)
    for row, method, path in re.findall(
        r"^\| (C\d+) \|[^\n]*?\| (PUT|DELETE) `(/v1/[^`]+)`", section(API_MD, "4"), re.MULTILINE
    )
}
# Contract calls of older plans that the phone's sync has no use for; the server keeps them.
NOT_SENT = {
    "C2": "C1 carries every set",
    "C4": "automatic counting is gone (2026-12-15), and with it 'Delete counting data'",
    "C5": "every import is deleted by its own C10",
    "C7": "the server deletes the summaries itself when the switch goes off (C8)",
}


@pytest.mark.parametrize("row", CONTRACT_ROWS)
def test_the_phone_sends_each_contract_call_or_has_a_reason(row: str) -> None:
    assert phone_sends(*CONTRACT_ROWS[row]) == (row not in NOT_SENT)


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
    assert problems("person.dart", "HeartRateSummary", summaries[0]) == set()
