"""Heart-rate summaries (API.md C6, C7, C8, `GET /v1/me/heart-rate`; DECISIONS D-16): stored only while the
person's switch is on, linked to a workout whichever arrives first, deleted with the switch, the workout or
C7, and never another person's."""

import asyncio
import json
import uuid
from typing import Any

import pytest
from sqlalchemy import func, select, text

from app.models.auth import UserSettings
from app.models.imports import HeartRateSummary
from app.repositories import heart_rate, users
from app.schemas.me import SettingsUpdate
from app.services import rate_limit
from tests.conftest import Api
from tests.helpers import (
    error_code,
    heart_rate_body,
    import_body,
    put_heart_rate,
    put_import,
    put_sets,
    put_workout,
    save_heart_rate_to_account,
    signed_in,
    users_service,
    values,
    wait_until_blocked_on,
    workout_body,
)

pytestmark = pytest.mark.integration

HC_REF = "health_connect:hc-record-1"  # C6's id for an import: "{platform}:{record id}"


async def summaries(api: Api) -> int:
    async with api.db() as session:
        return await session.scalar(select(func.count()).select_from(HeartRateSummary)) or 0


async def my_id(api: Api, headers: dict[str, str]) -> str:
    user_id: str = (await api.client.get("/api/v1/me", headers=headers)).json()["id"]
    return user_id


async def workout_heart_rate(api: Api, headers: dict[str, str], client_uuid: str) -> Any:
    return (await api.client.get(f"/api/v1/workouts/{client_uuid}", headers=headers)).json()["heart_rate"]


# --- the switch (D-16) ---


async def test_heart_rate_is_refused_while_the_switch_is_off(api: Api) -> None:
    headers = await signed_in(api)

    response = await put_heart_rate(api.client, headers, "workout", str(uuid.uuid4()))

    assert response.status_code == 422
    assert error_code(response) == "hr_sync_off"
    assert (await api.client.get("/api/v1/me", headers=headers)).json()["settings"]["hr_to_account"] is False
    assert await summaries(api) == 0


async def test_turning_the_switch_off_deletes_every_server_copy(api: Api) -> None:
    headers = await signed_in(api)
    await save_heart_rate_to_account(api.client, headers)
    await put_heart_rate(api.client, headers, "workout", str(uuid.uuid4()))
    await put_heart_rate(api.client, headers, "imported", HC_REF)

    switched = await save_heart_rate_to_account(api.client, headers, on=False)
    again = await put_heart_rate(api.client, headers, "imported", HC_REF)

    assert switched.status_code == 200
    assert switched.json()["hr_to_account"] is False
    assert await summaries(api) == 0
    assert error_code(again) == "hr_sync_off"


async def test_other_settings_leave_heart_rate_alone(api: Api) -> None:
    headers = await signed_in(api)
    await save_heart_rate_to_account(api.client, headers)
    await put_heart_rate(api.client, headers, "imported", HC_REF)

    await api.client.put("/api/v1/me/settings", json={"theme": "light"}, headers=headers)

    assert await summaries(api) == 1


async def consents(api: Api, headers: dict[str, str]) -> list[dict[str, Any]]:
    response = await api.client.get("/api/v1/me/consents", headers=headers)
    return [row for row in response.json()["items"] if row["kind"] == "heart_rate"]


async def test_the_switch_gives_and_withdraws_the_heart_rate_consent(api: Api) -> None:
    headers = await signed_in(api)
    assert await consents(api, headers) == []

    await save_heart_rate_to_account(api.client, headers)
    given = await consents(api, headers)
    await save_heart_rate_to_account(api.client, headers)  # already on: no second consent
    assert await consents(api, headers) == given
    await save_heart_rate_to_account(api.client, headers, on=False)
    withdrawn = await consents(api, headers)
    await save_heart_rate_to_account(api.client, headers)
    again = await consents(api, headers)

    assert [(row["version"], row["withdrawn_at"]) for row in given] == [("v1", None)]
    assert withdrawn[0]["accepted_at"] == given[0]["accepted_at"]
    assert withdrawn[0]["withdrawn_at"] is not None
    assert len(again) == 2
    assert [row["withdrawn_at"] is None for row in again] == [True, False]  # newest first


async def test_the_heart_rate_consent_cannot_be_posted(api: Api) -> None:
    headers = await signed_in(api)

    response = await api.client.post(
        "/api/v1/me/consents", json={"kind": "heart_rate", "version": "v1"}, headers=headers
    )

    assert response.status_code == 422
    assert await consents(api, headers) == []


async def test_an_upload_in_flight_finishes_before_the_switch_goes_off(api: Api) -> None:
    """The switch-off waits for an upload that already saw the switch on, then deletes that one too."""
    headers = await signed_in(api)
    await save_heart_rate_to_account(api.client, headers)
    user_id = uuid.UUID(await my_id(api, headers))

    async with api.db() as upload, api.db() as settings:
        assert await users.switch_is_on(upload, user_id, UserSettings.hr_to_account)
        switch_off = asyncio.create_task(
            users_service(api, settings).update_settings(user_id, SettingsUpdate(hr_to_account=False))
        )
        await wait_until_blocked_on(api)
        waited = not switch_off.done()
        await heart_rate.upsert(upload, user_id, "imported", HC_REF, {"average_bpm": 120, "max_bpm": 150})
        await upload.commit()
        await switch_off

    assert waited
    assert await summaries(api) == 0


async def test_an_upload_after_a_switch_off_in_flight_is_refused(api: Api) -> None:
    headers = await signed_in(api)
    await save_heart_rate_to_account(api.client, headers)
    user_id = uuid.UUID(await my_id(api, headers))

    async with api.db() as settings:
        user = await users_service(api, settings).load(user_id)
        user.settings.hr_to_account = False
        await settings.flush()  # the switch-off's UPDATE, not committed yet
        upload = asyncio.create_task(put_heart_rate(api.client, headers, "imported", HC_REF))
        await wait_until_blocked_on(api)
        waited = not upload.done()
        await settings.commit()

    assert waited
    assert error_code(await upload) == "hr_sync_off"
    assert await summaries(api) == 0


# --- linking, repeats and deletion ---


async def test_heart_rate_sent_before_the_workout_is_linked_when_it_arrives(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    await save_heart_rate_to_account(catalog_api.client, headers)
    body = workout_body()

    early = await put_heart_rate(catalog_api.client, headers, "workout", body["client_uuid"])
    created = await put_workout(catalog_api.client, headers, body)

    expected = {"kind": "workout", "ref": body["client_uuid"], **heart_rate_body()}
    assert early.status_code == 200
    assert early.json() == expected
    assert created.json()["heart_rate"] == expected
    assert await workout_heart_rate(catalog_api, headers, body["client_uuid"]) == expected


async def test_heart_rate_sent_after_the_workout_shows_with_it(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    await save_heart_rate_to_account(catalog_api.client, headers)
    body = workout_body()
    created = await put_workout(catalog_api.client, headers, body)

    await put_heart_rate(catalog_api.client, headers, "workout", body["client_uuid"].upper())

    assert created.json()["heart_rate"] is None
    assert (await workout_heart_rate(catalog_api, headers, body["client_uuid"]))["average_bpm"] == 128


async def test_the_same_summary_twice_is_one_row_and_an_edit_replaces_it(api: Api) -> None:
    headers = await signed_in(api)
    await save_heart_rate_to_account(api.client, headers)
    ref = str(uuid.uuid4())

    first = await put_heart_rate(api.client, headers, "workout", ref)
    second = await put_heart_rate(api.client, headers, "workout", ref.upper())
    edited = await put_heart_rate(
        api.client, headers, "workout", ref, heart_rate_body(max_bpm=170, device=None)
    )

    assert [first.status_code, second.status_code, edited.status_code] == [200, 200, 200]
    assert await summaries(api) == 1
    listed = (await api.client.get("/api/v1/me/heart-rate", headers=headers)).json()["items"]
    assert listed == [{"kind": "workout", "ref": ref, "average_bpm": 128, "max_bpm": 170, "device": None}]


async def test_one_id_on_a_workout_and_on_two_platforms_is_three_summaries(api: Api) -> None:
    headers = await signed_in(api)
    await save_heart_rate_to_account(api.client, headers)
    record_id = str(uuid.uuid4())

    await put_heart_rate(api.client, headers, "workout", record_id)
    await put_heart_rate(api.client, headers, "imported", f"health_connect:{record_id}")
    await put_heart_rate(api.client, headers, "imported", f"healthkit:{record_id}")

    assert await summaries(api) == 3


async def test_deleting_the_workout_deletes_its_heart_rate(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    await save_heart_rate_to_account(catalog_api.client, headers)
    synced, never_synced = workout_body(), str(uuid.uuid4())
    await put_workout(catalog_api.client, headers, synced)
    await put_heart_rate(catalog_api.client, headers, "workout", synced["client_uuid"])
    await put_heart_rate(catalog_api.client, headers, "workout", never_synced)
    await put_heart_rate(catalog_api.client, headers, "imported", HC_REF)

    for client_uuid in (synced["client_uuid"], never_synced):
        response = await catalog_api.client.delete(f"/api/v1/workouts/{client_uuid}", headers=headers)
        assert response.status_code == 204

    listed = (await catalog_api.client.get("/api/v1/me/heart-rate", headers=headers)).json()["items"]
    assert [row["ref"] for row in listed] == [HC_REF]


async def test_c7_deletes_every_summary_and_repeats_as_204(api: Api) -> None:
    headers = await signed_in(api)
    await save_heart_rate_to_account(api.client, headers)
    await put_heart_rate(api.client, headers, "workout", str(uuid.uuid4()))
    await put_heart_rate(api.client, headers, "imported", HC_REF)

    responses = [await api.client.delete("/api/v1/me/heart-rate", headers=headers) for _ in range(2)]

    assert [response.status_code for response in responses] == [204, 204]
    assert await summaries(api) == 0
    # The switch is the person's choice; C7 only deletes (the phone turns it off with C8).
    assert (await api.client.get("/api/v1/me", headers=headers)).json()["settings"]["hr_to_account"] is True


# --- another person's (owner-only) ---


async def delete_summary(api: Api, headers: dict[str, str], kind: str, ref: str) -> Any:
    return await api.client.delete(f"/api/v1/heart-rate/{kind}/{ref}", headers=headers)


async def test_c11_deletes_one_summary_and_leaves_its_workout(catalog_api: Api) -> None:
    """Separating a merged import: the workout's summary goes, the import's own is sent and stays."""
    headers = await signed_in(catalog_api)
    await save_heart_rate_to_account(catalog_api.client, headers)
    workout = workout_body()
    await put_workout(catalog_api.client, headers, workout)
    await put_heart_rate(catalog_api.client, headers, "workout", workout["client_uuid"])
    await put_heart_rate(catalog_api.client, headers, "imported", HC_REF)
    await put_heart_rate(catalog_api.client, headers, "imported", "healthkit:hc-record-1")

    # Any spelling of the uuid, as for C6.
    deleted = [
        await delete_summary(catalog_api, headers, "workout", workout["client_uuid"].upper())
        for _ in range(2)
    ]

    assert [response.status_code for response in deleted] == [204, 204]
    assert await workout_heart_rate(catalog_api, headers, workout["client_uuid"]) is None
    assert (await delete_summary(catalog_api, headers, "imported", HC_REF)).status_code == 204
    left = (await catalog_api.client.get("/api/v1/me/heart-rate", headers=headers)).json()["items"]
    assert [row["ref"] for row in left] == ["healthkit:hc-record-1"]


async def test_c11_works_while_the_switch_is_off_and_past_the_daily_cap(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = await signed_in(api)
    await save_heart_rate_to_account(api.client, headers)
    await put_heart_rate(api.client, headers, "imported", HC_REF)
    async with api.db() as session:  # only the flag: turning it off through the API deletes every summary
        await session.execute(text("UPDATE user_settings SET hr_to_account = false"))
        await session.commit()

    async def no_uploads_left(*_: Any) -> None:
        raise AssertionError("a deletion must not use the daily upload limit")

    monkeypatch.setattr(rate_limit, "count_health_upload", no_uploads_left)

    assert (await delete_summary(api, headers, "imported", HC_REF)).status_code == 204
    assert await summaries(api) == 0


async def test_the_phones_encoded_colon_is_the_same_summary(api: Api) -> None:
    """The phone sends `health_connect%3Ahc-record-1` in the path (C6 and C11)."""
    headers = await signed_in(api)
    await save_heart_rate_to_account(api.client, headers)
    encoded = HC_REF.replace(":", "%3A")

    sent = await put_heart_rate(api.client, headers, "imported", encoded)
    await put_heart_rate(api.client, headers, "imported", HC_REF)
    stored = await summaries(api)
    deleted = await delete_summary(api, headers, "imported", encoded)

    assert (sent.status_code, sent.json()["ref"]) == (200, HC_REF)
    assert stored == 1
    assert (deleted.status_code, await summaries(api)) == (204, 0)


async def test_c11_never_touches_another_persons_summary(api: Api) -> None:
    asha = await signed_in(api)
    ravi = await signed_in(api, "ravi@example.com")
    await save_heart_rate_to_account(api.client, asha)
    client_uuid = str(uuid.uuid4())
    await put_heart_rate(api.client, asha, "workout", client_uuid)
    await put_heart_rate(api.client, asha, "imported", HC_REF)

    responses = [
        await delete_summary(api, ravi, "workout", client_uuid),
        await delete_summary(api, ravi, "imported", HC_REF),
    ]

    assert [response.status_code for response in responses] == [204, 204]
    assert await summaries(api) == 2


async def test_another_person_never_sees_or_touches_your_heart_rate(catalog_api: Api) -> None:
    asha = await signed_in(catalog_api, "asha@example.com")
    ravi = await signed_in(catalog_api, "ravi@example.com")
    for headers in (asha, ravi):
        await save_heart_rate_to_account(catalog_api.client, headers)
    body = workout_body()
    # Ravi sends a summary for Asha's workout id first: it is his own row, never part of her workout.
    theirs = await put_heart_rate(
        catalog_api.client, ravi, "workout", body["client_uuid"], heart_rate_body(average_bpm=90)
    )
    await put_workout(catalog_api.client, asha, body)
    await put_heart_rate(catalog_api.client, asha, "workout", body["client_uuid"])

    ravi_reads = await catalog_api.client.get(f"/api/v1/workouts/{body['client_uuid']}", headers=ravi)
    asha_sees = await workout_heart_rate(catalog_api, asha, body["client_uuid"])
    await catalog_api.client.delete("/api/v1/me/heart-rate", headers=ravi)
    await catalog_api.client.delete(f"/api/v1/workouts/{body['client_uuid']}", headers=ravi)

    assert theirs.status_code == 200
    assert ravi_reads.status_code == 404
    assert error_code(ravi_reads) == "not_found"
    assert asha_sees["average_bpm"] == 128
    assert (await workout_heart_rate(catalog_api, asha, body["client_uuid"]))["average_bpm"] == 128
    assert len((await catalog_api.client.get("/api/v1/me/heart-rate", headers=asha)).json()["items"]) == 1
    assert (await catalog_api.client.get("/api/v1/me/heart-rate", headers=ravi)).json()["items"] == []


# --- the list ---


async def test_the_list_pages_newest_first_without_a_total(api: Api) -> None:
    headers = await signed_in(api)
    await save_heart_rate_to_account(api.client, headers)
    for n in range(5):
        await put_heart_rate(api.client, headers, "imported", f"health_connect:hc-record-{n}")

    first = (await api.client.get("/api/v1/me/heart-rate?limit=3", headers=headers)).json()
    second = (
        await api.client.get(f"/api/v1/me/heart-rate?limit=3&cursor={first['next_cursor']}", headers=headers)
    ).json()

    assert set(first) == {"items", "next_cursor"}
    assert [row["ref"] for row in first["items"] + second["items"]] == [
        f"health_connect:hc-record-{n}" for n in range(4, -1, -1)
    ]
    assert second["next_cursor"] is None


@pytest.mark.parametrize("query", ["limit=0", "limit=201", "cursor=bm90IGEgY3Vyc29y"])
async def test_a_bad_page_is_422(api: Api, query: str) -> None:
    headers = await signed_in(api)

    response = await api.client.get(f"/api/v1/me/heart-rate?{query}", headers=headers)

    assert response.status_code == 422


# --- bounds (API.md §4.3) ---

ACCEPTED = [
    {"average_bpm": 25, "max_bpm": 25},
    {"average_bpm": 250, "max_bpm": 250, "device": "d" * 248},
    {"average_bpm": 120, "max_bpm": 150},  # no device key at all
]
REFUSED = [
    ({"average_bpm": 24, "max_bpm": 150}, "average_bpm"),
    ({"average_bpm": 120, "max_bpm": 251}, "max_bpm"),
    ({"average_bpm": 150, "max_bpm": 149}, "max_bpm"),
    ({"average_bpm": 120}, "max_bpm"),
    ({"average_bpm": 120.5, "max_bpm": 150}, "average_bpm"),
    ({"average_bpm": 120, "max_bpm": 150, "device": "d" * 249}, "device"),
    ({"average_bpm": 120, "max_bpm": 150, "device": "strap\x00"}, "device"),
]


@pytest.mark.parametrize("body", ACCEPTED)
async def test_heart_rate_bounds_just_inside_are_accepted(api: Api, body: dict[str, Any]) -> None:
    headers = await signed_in(api)
    await save_heart_rate_to_account(api.client, headers)

    response = await put_heart_rate(api.client, headers, "imported", HC_REF, body)

    assert response.status_code == 200, response.text


@pytest.mark.parametrize(("body", "field"), REFUSED)
async def test_heart_rate_bounds_just_outside_are_422(api: Api, body: dict[str, Any], field: str) -> None:
    headers = await signed_in(api)
    await save_heart_rate_to_account(api.client, headers)

    response = await put_heart_rate(api.client, headers, "imported", HC_REF, body)

    assert response.status_code == 422
    assert list(response.json()["error"]["fields"]) == [field]


@pytest.mark.parametrize(
    ("kind", "ref", "field"),
    [
        ("watch", HC_REF, "kind"),
        ("workout", "not-a-uuid", "id"),
        ("imported", "health_connect:" + "x" * 256, "id"),
        ("imported", "health_connect:two%20words", "id"),
        ("imported", "hc-record-1", "id"),  # no platform
        ("imported", "garmin:hc-record-1", "id"),
    ],
)
async def test_a_bad_kind_or_id_is_422(api: Api, kind: str, ref: str, field: str) -> None:
    headers = await signed_in(api)
    await save_heart_rate_to_account(api.client, headers)

    responses = [
        await put_heart_rate(api.client, headers, kind, ref),
        await delete_summary(api, headers, kind, ref),
    ]

    for response in responses:
        assert response.status_code == 422
        assert list(response.json()["error"]["fields"]) == [field]


async def test_a_record_id_of_255_characters_is_accepted(api: Api) -> None:
    headers = await signed_in(api)
    await save_heart_rate_to_account(api.client, headers)

    response = await put_heart_rate(api.client, headers, "imported", "healthkit:" + "x" * 255)

    assert response.status_code == 200


async def test_more_than_500_health_uploads_a_day_are_429(api: Api) -> None:
    headers = await signed_in(api)
    await save_heart_rate_to_account(api.client, headers)
    user_id = await my_id(api, headers)
    for _ in range(500):  # C6 + C9 earlier today
        await rate_limit.retry_after(api.app.state.redis, f"health_day:{user_id}", 500, 24 * 3600)

    response = await put_heart_rate(api.client, headers, "imported", HC_REF)

    assert response.status_code == 429
    assert error_code(response) == "rate_limited"


async def health_uploads_today(api: Api, user_id: str) -> int:
    return int(await api.app.state.redis.llen(f"rlw:health_day:{user_id}"))


async def test_refused_uploads_do_not_use_up_the_day(api: Api) -> None:
    headers = await signed_in(api)
    user_id = await my_id(api, headers)

    switch_off = await put_heart_rate(api.client, headers, "imported", HC_REF)
    await save_heart_rate_to_account(api.client, headers)
    invalid = await put_heart_rate(api.client, headers, "imported", HC_REF, heart_rate_body(max_bpm=999))
    no_platform = await put_heart_rate(api.client, headers, "imported", "hc-record-1")
    bad_import = await put_import(api.client, headers, "hc-record-1", import_body(duration_s=0))
    assert await health_uploads_today(api, user_id) == 0
    saved = await put_heart_rate(api.client, headers, "imported", HC_REF)
    imported = await put_import(api.client, headers, "hc-record-1")

    assert [r.status_code for r in (switch_off, invalid, no_platform, bad_import)] == [422] * 4
    assert (saved.status_code, imported.status_code) == (200, 201)
    assert await health_uploads_today(api, user_id) == 2


# --- logs (ARCHITECTURE §13: no health values, import contents or ids) ---


async def test_a_full_heart_rate_and_import_sync_logs_no_values_or_ids(
    catalog_api: Api, capsys: pytest.CaptureFixture[str]
) -> None:
    headers = await signed_in(catalog_api)
    await save_heart_rate_to_account(catalog_api.client, headers)
    body = workout_body()
    record_id = "hc-7f3e-private-record"
    note = "Knee felt odd on the stairs"
    summary = heart_rate_body(average_bpm=131, max_bpm=169, device="Asha's strap")
    await put_workout(catalog_api.client, headers, body)
    await put_sets(catalog_api.client, headers, body)
    await put_heart_rate(catalog_api.client, headers, "workout", body["client_uuid"], summary)
    await put_import(
        catalog_api.client, headers, record_id, import_body(note=note, recorded_by="Watch Co app")
    )
    await put_heart_rate(catalog_api.client, headers, "imported", f"health_connect:{record_id}", summary)
    await put_heart_rate(
        catalog_api.client, headers, "imported", f"health_connect:{record_id}", heart_rate_body(max_bpm=999)
    )
    await catalog_api.client.get("/api/v1/me/heart-rate", headers=headers)
    await catalog_api.client.get("/api/v1/imported-workouts", headers=headers)
    await catalog_api.client.delete("/api/v1/me/imported-workouts", headers=headers)
    await save_heart_rate_to_account(catalog_api.client, headers, on=False)

    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    logged = list(values(lines))
    text = json.dumps(lines)

    assert lines
    assert not {131, 169, 999} & {value for value in logged if isinstance(value, int)}
    for secret in (record_id, note, "Asha's strap", "Watch Co app", body["client_uuid"]):
        assert secret not in text
