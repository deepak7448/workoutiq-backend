"""Workouts imported from the health app (API.md C9, C5, `GET /v1/imported-workouts`, History): one row per
(person, platform, record id), the duplicate choice and overlap as the phone sent them, the C5 deletion scope,
and never another person's."""

import asyncio
import uuid
from typing import Any

import pytest
from sqlalchemy import func, select

from app.models.imports import HeartRateSummary, ImportedWorkout
from app.repositories import imports
from tests.conftest import Api
from tests.helpers import (
    error_code,
    heart_rate_body,
    import_body,
    put_heart_rate,
    put_import,
    put_workout,
    save_heart_rate_to_account,
    signed_in,
    wait_until_blocked_on,
    workout_body,
)

pytestmark = pytest.mark.integration


async def count(api: Api, model: Any) -> int:
    async with api.db() as session:
        return await session.scalar(select(func.count()).select_from(model)) or 0


async def listed(api: Api, headers: dict[str, str]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = (await api.client.get("/api/v1/imported-workouts", headers=headers)).json()[
        "items"
    ]
    return items


async def history(api: Api, headers: dict[str, str]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = (await api.client.get("/api/v1/workouts", headers=headers)).json()["items"]
    return items


# --- one row per record ---


async def test_the_same_import_twice_is_one_row(api: Api) -> None:
    headers = await signed_in(api)

    first = await put_import(api.client, headers, "hc-record-1")
    second = await put_import(api.client, headers, "hc-record-1")

    assert (first.status_code, second.status_code) == (201, 200)
    assert first.json() == second.json()
    assert first.json()["source_record_id"] == "hc-record-1"
    assert first.json()["started_at"] == "2026-12-01T19:20:00+05:30"
    assert await count(api, ImportedWorkout) == 1


async def test_a_new_note_or_choice_replaces_the_import(api: Api) -> None:
    headers = await signed_in(api)
    first = await put_import(api.client, headers, "hc-record-1")

    edited = await put_import(
        api.client,
        headers,
        "hc-record-1",
        import_body(note="Stairs at the end", duplicate_choice="keep_both"),
    )

    assert edited.status_code == 200
    assert edited.json()["id"] == first.json()["id"]
    assert [(row["note"], row["duplicate_choice"]) for row in await listed(api, headers)] == [
        ("Stairs at the end", "keep_both")
    ]


async def test_duplicates_are_per_person_platform_and_record_id(api: Api) -> None:
    asha = await signed_in(api, "asha@example.com")
    ravi = await signed_in(api, "ravi@example.com")

    await put_import(api.client, asha, "rec-1")
    await put_import(api.client, asha, "rec-1", platform="healthkit")
    await put_import(api.client, asha, "rec-2")
    await put_import(api.client, ravi, "rec-1", import_body(note="Ravi's"))

    assert await count(api, ImportedWorkout) == 4
    asha_rows = await listed(api, asha)
    assert sorted((row["source_platform"], row["source_record_id"]) for row in asha_rows) == [
        ("health_connect", "rec-1"),
        ("health_connect", "rec-2"),
        ("healthkit", "rec-1"),
    ]
    assert all(row["note"] is None for row in asha_rows)


# --- the duplicate choice and the overlap (wearables.json duplicate_rule) ---


async def test_history_shows_imports_as_the_phone_does(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    workout = workout_body()
    await put_workout(catalog_api.client, headers, workout)
    overlap = {"overlaps_workout_client_uuid": workout["client_uuid"]}
    await put_import(
        catalog_api.client, headers, "alone", import_body(started_at="2026-12-02T07:00:00+05:30")
    )
    await put_import(
        catalog_api.client, headers, "kept", import_body(duplicate_choice="keep_both", **overlap)
    )
    await put_import(catalog_api.client, headers, "merged", import_body(duplicate_choice="merge", **overlap))
    await put_import(catalog_api.client, headers, "waiting", import_body(**overlap))

    shown = await history(catalog_api, headers)

    imported = [row for row in shown if row["source"] == "imported"]
    assert len(shown) == 3
    assert {row["started_at"] for row in imported} == {
        "2026-12-02T07:00:00+05:30",
        "2026-12-01T19:20:00+05:30",
    }
    assert all(
        (row["client_uuid"], row["name"], row["exercise_count"], row["set_count"])
        == (None, "strength_training", 0, 0)
        for row in imported
    )
    # Every import is in the import list, the one waiting for a choice included.
    assert len(await listed(catalog_api, headers)) == 4


async def test_an_import_may_name_a_workout_that_arrives_later(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    await save_heart_rate_to_account(catalog_api.client, headers)
    workout = workout_body()
    merged = import_body(duplicate_choice="merge", overlaps_workout_client_uuid=workout["client_uuid"])

    response = await put_import(catalog_api.client, headers, "hc-record-1", merged)
    await put_workout(catalog_api.client, headers, workout)
    await put_heart_rate(catalog_api.client, headers, "workout", workout["client_uuid"])
    await catalog_api.client.delete("/api/v1/me/imported-workouts", headers=headers)

    assert response.status_code == 201
    assert response.json()["overlaps_workout_client_uuid"] == workout["client_uuid"]
    stored = await catalog_api.client.get(f"/api/v1/workouts/{workout['client_uuid']}", headers=headers)
    assert stored.json()["heart_rate"] is None  # the merged heart rate went with the import


# --- C5 ---


async def test_c5_removes_the_imports_and_the_heart_rate_merged_from_them(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    await save_heart_rate_to_account(catalog_api.client, headers)
    merged_into, untouched = workout_body(), workout_body()
    untouched["client_uuid"] = str(uuid.uuid4())
    for workout in (merged_into, untouched):
        await put_workout(catalog_api.client, headers, workout)
        await put_heart_rate(catalog_api.client, headers, "workout", workout["client_uuid"])
    overlap = {"overlaps_workout_client_uuid": merged_into["client_uuid"]}
    await put_import(catalog_api.client, headers, "merged", import_body(duplicate_choice="merge", **overlap))
    await put_import(catalog_api.client, headers, "kept", import_body(duplicate_choice="keep_both"))
    await put_heart_rate(catalog_api.client, headers, "imported", "health_connect:kept")
    await put_heart_rate(catalog_api.client, headers, "imported", "health_connect:never-uploaded")

    responses = [
        await catalog_api.client.delete("/api/v1/me/imported-workouts", headers=headers) for _ in range(2)
    ]

    assert [response.status_code for response in responses] == [204, 204]
    assert await count(catalog_api, ImportedWorkout) == 0
    left = (await catalog_api.client.get("/api/v1/me/heart-rate", headers=headers)).json()["items"]
    assert [(row["kind"], row["ref"]) for row in left] == [("workout", untouched["client_uuid"])]
    assert all(row["source"] == "app" for row in await history(catalog_api, headers))


async def delete_import(
    api: Api, headers: dict[str, str], record_id: str, platform: str = "health_connect"
) -> int:
    path = f"/api/v1/imported-workouts/{platform}/{record_id}"
    return (await api.client.delete(path, headers=headers)).status_code


async def test_c10_removes_one_import_and_the_heart_rate_that_came_from_it(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    await save_heart_rate_to_account(catalog_api.client, headers)
    merged_into, untouched = workout_body(), workout_body(client_uuid=str(uuid.uuid4()))
    for workout in (merged_into, untouched):
        await put_workout(catalog_api.client, headers, workout)
        await put_heart_rate(catalog_api.client, headers, "workout", workout["client_uuid"])
    merges = {
        "rec-1": import_body(
            duplicate_choice="merge", overlaps_workout_client_uuid=merged_into["client_uuid"]
        ),
        # Kept apart from the workout it overlaps, so that workout's heart rate isn't from the import.
        "rec-2": import_body(
            duplicate_choice="keep_both", overlaps_workout_client_uuid=untouched["client_uuid"]
        ),
    }
    for platform in ("health_connect", "healthkit"):
        await put_import(catalog_api.client, headers, "rec-1", platform=platform)
        await put_heart_rate(catalog_api.client, headers, "imported", f"{platform}:rec-1")
    for record_id, body in merges.items():
        await put_import(catalog_api.client, headers, record_id, body)

    statuses = [await delete_import(catalog_api, headers, "rec-1") for _ in range(2)]

    assert statuses == [204, 204]
    left = {(row["source_platform"], row["source_record_id"]) for row in await listed(catalog_api, headers)}
    assert left == {("healthkit", "rec-1"), ("health_connect", "rec-2")}
    summaries = (await catalog_api.client.get("/api/v1/me/heart-rate", headers=headers)).json()["items"]
    assert {row["ref"] for row in summaries} == {"healthkit:rec-1", untouched["client_uuid"]}
    assert await delete_import(catalog_api, headers, "rec-2") == 204
    summaries = (await catalog_api.client.get("/api/v1/me/heart-rate", headers=headers)).json()["items"]
    assert {row["ref"] for row in summaries} == {"healthkit:rec-1", untouched["client_uuid"]}


async def workout_with_heart_rate(api: Api, headers: dict[str, str]) -> str:
    await save_heart_rate_to_account(api.client, headers)
    workout = workout_body()
    await put_workout(api.client, headers, workout)
    await put_heart_rate(api.client, headers, "workout", workout["client_uuid"])
    client_uuid: str = workout["client_uuid"]
    return client_uuid


async def test_c10_keeps_the_heart_rate_while_another_import_is_merged_into_the_workout(
    catalog_api: Api,
) -> None:
    headers = await signed_in(catalog_api)
    client_uuid = await workout_with_heart_rate(catalog_api, headers)
    merged = import_body(duplicate_choice="merge", overlaps_workout_client_uuid=client_uuid)
    for record_id in ("first", "second"):
        await put_import(catalog_api.client, headers, record_id, merged)
    # Says `merge` but names no workout: it holds nothing back.
    await put_import(catalog_api.client, headers, "nowhere", import_body(duplicate_choice="merge"))

    await delete_import(catalog_api, headers, "first")
    after_first = await count(catalog_api, HeartRateSummary)
    await delete_import(catalog_api, headers, "second")

    assert after_first == 1
    assert await count(catalog_api, HeartRateSummary) == 0


async def test_c10_deletes_heart_rate_whose_import_never_arrived(api: Api) -> None:
    headers = await signed_in(api)
    await save_heart_rate_to_account(api.client, headers)
    await put_heart_rate(api.client, headers, "imported", "health_connect:rec-1")

    assert await delete_import(api, headers, "rec-1") == 204
    assert await count(api, HeartRateSummary) == 0


async def test_c9_and_c10_take_an_encoded_colon(api: Api) -> None:
    headers = await signed_in(api)
    sent = await put_import(api.client, headers, "a%3Ab")

    assert sent.json()["source_record_id"] == "a:b"
    assert await delete_import(api, headers, "a%3Ab") == 204
    assert await listed(api, headers) == []


@pytest.mark.parametrize("path", ["/imported-workouts/health_connect/rec-1", "/me/imported-workouts"])
async def test_a_merge_saved_during_the_deletion_loses_its_heart_rate_too(
    catalog_api: Api, path: str
) -> None:
    """C9's `merge` is written but not committed when the deletion (C10, C5) starts."""
    headers = await signed_in(catalog_api)
    client_uuid = await workout_with_heart_rate(catalog_api, headers)
    await put_import(catalog_api.client, headers, "rec-1")
    async with catalog_api.db() as session:
        row = await session.scalar(select(ImportedWorkout))
        assert row
        row.duplicate_choice, row.overlaps_workout_client_uuid = "merge", uuid.UUID(client_uuid)
        await session.flush()
        deletion = asyncio.create_task(catalog_api.client.delete(f"/api/v1{path}", headers=headers))
        await wait_until_blocked_on(catalog_api, "imported_workouts")
        await session.commit()

    assert (await deletion).status_code == 204
    assert await count(catalog_api, ImportedWorkout) == 0
    assert await count(catalog_api, HeartRateSummary) == 0


async def test_two_deletions_at_once_leave_no_merged_heart_rate(catalog_api: Api) -> None:
    """Each would otherwise still see the other's import as merged and leave the summary behind."""
    headers = await signed_in(catalog_api)
    client_uuid = await workout_with_heart_rate(catalog_api, headers)
    merged = import_body(duplicate_choice="merge", overlaps_workout_client_uuid=client_uuid)
    for record_id in ("first", "second"):
        await put_import(catalog_api.client, headers, record_id, merged)
    async with catalog_api.db() as session:
        user_id = await session.scalar(select(ImportedWorkout.user_id).limit(1))
        assert user_id
        await imports.delete_one(session, user_id, "health_connect", "first", "health_connect:first")
        second = asyncio.create_task(delete_import(catalog_api, headers, "second"))
        await wait_until_blocked_on(catalog_api, "advisory")
        await session.commit()

    assert await second == 204
    assert await count(catalog_api, HeartRateSummary) == 0


async def test_an_import_deleted_by_c10_can_be_sent_again(api: Api) -> None:
    headers = await signed_in(api)
    await put_import(api.client, headers, "rec-1")
    await delete_import(api, headers, "rec-1")

    assert (await put_import(api.client, headers, "rec-1")).status_code == 201


async def test_c10_never_touches_another_persons_rows(catalog_api: Api) -> None:
    """Ravi has an import with the same record id, which he says was merged into Asha's workout."""
    asha = await signed_in(catalog_api)
    ravi = await signed_in(catalog_api, "ravi@example.com")
    await save_heart_rate_to_account(catalog_api.client, asha)
    workout = workout_body()
    await put_workout(catalog_api.client, asha, workout)
    await put_heart_rate(catalog_api.client, asha, "workout", workout["client_uuid"])
    await put_import(catalog_api.client, asha, "rec-1")
    await put_heart_rate(catalog_api.client, asha, "imported", "health_connect:rec-1")

    before_his = await delete_import(catalog_api, ravi, "rec-1")
    claim = import_body(duplicate_choice="merge", overlaps_workout_client_uuid=workout["client_uuid"])
    await put_import(catalog_api.client, ravi, "rec-1", claim)
    his = await delete_import(catalog_api, ravi, "rec-1")

    assert (before_his, his) == (204, 204)
    assert [row["source_record_id"] for row in await listed(catalog_api, asha)] == ["rec-1"]
    assert await count(catalog_api, HeartRateSummary) == 2
    assert await listed(catalog_api, ravi) == []


async def test_another_persons_merge_never_reaches_your_workout(catalog_api: Api) -> None:
    """Ravi claims his import was merged into Asha's workout: his C5 must leave her heart rate alone."""
    asha = await signed_in(catalog_api, "asha@example.com")
    ravi = await signed_in(catalog_api, "ravi@example.com")
    await save_heart_rate_to_account(catalog_api.client, asha)
    workout = workout_body()
    await put_workout(catalog_api.client, asha, workout)
    await put_heart_rate(catalog_api.client, asha, "workout", workout["client_uuid"])
    await put_import(catalog_api.client, asha, "hers")
    claim = import_body(duplicate_choice="merge", overlaps_workout_client_uuid=workout["client_uuid"])

    created = await put_import(catalog_api.client, ravi, "his", claim)
    await save_heart_rate_to_account(catalog_api.client, ravi)
    await put_heart_rate(
        catalog_api.client, ravi, "imported", "health_connect:hers"
    )  # his row, under her record id
    asha_rows = await listed(catalog_api, asha)
    await catalog_api.client.delete("/api/v1/me/imported-workouts", headers=ravi)

    assert created.status_code == 201
    assert await count(catalog_api, HeartRateSummary) == 1
    assert [(row["source_record_id"], row["heart_rate"]) for row in asha_rows] == [("hers", None)]
    assert [row["source_record_id"] for row in await listed(catalog_api, asha)] == ["hers"]
    assert await listed(catalog_api, ravi) == []
    assert len(await history(catalog_api, asha)) == 2  # her workout and her import, nothing of his


# --- the list ---


async def test_the_list_is_newest_first_with_each_imports_heart_rate(api: Api) -> None:
    headers = await signed_in(api)
    await save_heart_rate_to_account(api.client, headers)
    for day in range(1, 6):
        await put_import(
            api.client, headers, f"rec-{day}", import_body(started_at=f"2026-12-0{day}T07:00:00Z")
        )
    await put_heart_rate(
        api.client, headers, "imported", "health_connect:rec-5", heart_rate_body(device=None)
    )

    first = (await api.client.get("/api/v1/imported-workouts?limit=3", headers=headers)).json()
    rest = (
        await api.client.get(
            f"/api/v1/imported-workouts?limit=3&cursor={first['next_cursor']}", headers=headers
        )
    ).json()

    rows = first["items"] + rest["items"]
    assert [row["source_record_id"] for row in rows] == ["rec-5", "rec-4", "rec-3", "rec-2", "rec-1"]
    assert rows[0]["heart_rate"] == {
        "kind": "imported",
        "ref": "health_connect:rec-5",
        "average_bpm": 128,
        "max_bpm": 161,
        "device": None,
    }
    assert all(row["heart_rate"] is None for row in rows[1:])
    assert rest["next_cursor"] is None
    assert set(first) == {"items", "next_cursor"}


async def test_one_record_id_on_two_platforms_keeps_its_own_heart_rate(api: Api) -> None:
    headers = await signed_in(api)
    await save_heart_rate_to_account(api.client, headers)
    for platform, max_bpm in [("health_connect", 150), ("healthkit", 170)]:
        body = heart_rate_body(max_bpm=max_bpm)
        await put_heart_rate(api.client, headers, "imported", f"{platform}:rec-1", body)

    android = await put_import(api.client, headers, "rec-1", platform="health_connect")
    iphone = await put_import(api.client, headers, "rec-1", platform="healthkit")
    rows = await listed(api, headers)

    assert android.json()["heart_rate"]["max_bpm"] == 150
    assert iphone.json()["heart_rate"]["max_bpm"] == 170
    assert {row["source_platform"]: row["heart_rate"]["max_bpm"] for row in rows} == {
        "health_connect": 150,
        "healthkit": 170,
    }


async def test_the_upload_answer_carries_heart_rate_sent_earlier(api: Api) -> None:
    headers = await signed_in(api)
    await save_heart_rate_to_account(api.client, headers)
    await put_heart_rate(api.client, headers, "imported", "health_connect:rec-1")

    response = await put_import(api.client, headers, "rec-1")

    assert response.json()["heart_rate"]["max_bpm"] == 161


# --- bounds (API.md §4.2, §4.3) ---

ACCEPTED = [
    {"duration_s": 1},
    {"duration_s": 86_400},
    {"note": "n" * 500, "recorded_by": "r" * 120},
    {"type": "walking", "duplicate_choice": "keep_both"},
    {"started_at": "2026-12-01T19:20:00-03:30"},
]
REFUSED = [
    ({"duration_s": 0}, "duration_s"),
    ({"duration_s": 86_401}, "duration_s"),
    ({"note": "n" * 501}, "note"),
    ({"recorded_by": "r" * 121}, "recorded_by"),
    ({"note": "a\x00b"}, "note"),
    ({"type": "cycling"}, "type"),
    ({"duplicate_choice": "pending"}, "duplicate_choice"),
    ({"overlaps_workout_client_uuid": "w_123"}, "overlaps_workout_client_uuid"),
    ({"started_at": "2026-12-01T19:20:00"}, "started_at"),
    ({"started_at": "2199-01-01T00:00:00Z"}, "started_at"),
    ({"started_at": "1999-12-31T23:59:59Z"}, "started_at"),
]


@pytest.mark.parametrize("changes", ACCEPTED)
async def test_import_bounds_just_inside_are_accepted(api: Api, changes: dict[str, Any]) -> None:
    headers = await signed_in(api)

    response = await put_import(api.client, headers, "rec-1", import_body(**changes))

    assert response.status_code == 201, response.text


@pytest.mark.parametrize(("changes", "field"), REFUSED)
async def test_import_bounds_just_outside_are_422(api: Api, changes: dict[str, Any], field: str) -> None:
    headers = await signed_in(api)

    response = await put_import(api.client, headers, "rec-1", import_body(**changes))

    assert response.status_code == 422
    assert error_code(response) == "validation_failed"
    assert list(response.json()["error"]["fields"]) == [field]
    assert await count(api, ImportedWorkout) == 0


@pytest.mark.parametrize(
    ("platform", "record_id", "field"),
    [
        ("garmin", "rec-1", "platform"),
        ("healthkit", "x" * 256, "source_record_id"),
        ("healthkit", "a%20b", "source_record_id"),
    ],
)
async def test_a_bad_platform_or_record_id_is_422(
    api: Api, platform: str, record_id: str, field: str
) -> None:
    headers = await signed_in(api)

    path = f"/api/v1/imported-workouts/{platform}/{record_id}"
    responses = [
        await put_import(api.client, headers, record_id, platform=platform),
        await api.client.delete(path, headers=headers),
    ]

    for response in responses:
        assert response.status_code == 422
        assert list(response.json()["error"]["fields"]) == [field]


async def test_a_body_over_1_mb_is_413(api: Api) -> None:
    headers = await signed_in(api)

    response = await put_import(api.client, headers, "rec-1", import_body(note="n" * 1_000_001))

    assert response.status_code == 413
    assert error_code(response) == "payload_too_large"
