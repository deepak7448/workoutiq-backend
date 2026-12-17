"""Food and water logs (API.md §10) against the phone's nutrition_math.dart, and body measurements (§11)."""

import json
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import pytest

from tests.conftest import Api
from tests.helpers import error_code, signed_in

pytestmark = pytest.mark.integration

MEALS = "/api/v1/nutrition/meals"
WATER = "/api/v1/nutrition/water"


def display(value: float, step: str) -> Decimal:
    """foods.json display_rounding: half up to `step`."""
    steps = (Decimal(str(value)) / Decimal(step)).quantize(Decimal(1), ROUND_HALF_UP)
    return steps * Decimal(step)


def grams_display(value: float) -> Decimal:
    return display(value, "1" if value >= 10 else "0.5")


async def log(api: Api, headers: dict[str, str], body: dict[str, Any], key: str | None = None) -> Any:
    return await api.client.post(
        MEALS, json=body, headers=headers | {"Idempotency-Key": key or body["client_id"]}
    )


def entry(**changes: Any) -> dict[str, Any]:
    return {
        "client_id": "fl_1",
        "eaten_on": "2026-12-03",
        "meal": "breakfast",
        "food_id": "paneer",
        "portion_id": "g",
        "quantity": 100,
    } | changes


async def test_the_demo_day_totals_match_the_phone(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    demo = json.loads((catalog_api.app.state.settings.seed_data_dir / "demo.json").read_text())
    food_log = demo["progress"]["food_log"]
    for item in food_log["entries"]:
        body = {
            "client_id": item["id"],
            "eaten_on": food_log["date"],
            "meal": item["meal"],
            "food_id": item["food_id"],
            "portion_id": item["portion_id"],
            "quantity": item["quantity"],
            "logged_at": item["logged_at"],
        }
        assert (await log(catalog_api, headers, body)).status_code == 201

    listed = (await catalog_api.client.get(MEALS, params={"date": "2026-12-03"}, headers=headers)).json()
    summary = await catalog_api.client.get(
        "/api/v1/nutrition/summary", params={"date": "2026-12-03"}, headers=headers
    )

    (totals,) = listed["day_totals"]
    shown = (
        display(totals["kcal"], "5"),
        grams_display(totals["protein_g"]),
        grams_display(totals["carbs_g"]),
        grams_display(totals["fat_g"]),
    )
    assert shown == tuple(map(Decimal, (1450, 107, 157, 44)))
    assert len(listed["items"]) == len(food_log["entries"])
    assert listed["estimate"] is True
    assert summary.json()["kcal"] == totals["kcal"]


async def test_paneer_per_100_g_and_one_cube(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)

    grams = (await log(catalog_api, headers, entry())).json()
    cube = (await log(catalog_api, headers, entry(client_id="fl_2", portion_id="cube", quantity=1))).json()

    assert display(grams["kcal"], "5") == 325
    assert cube["grams"] == 16.0
    assert display(cube["kcal"], "5") == 50


async def test_a_repeated_post_answers_the_stored_entry(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    first = await log(catalog_api, headers, entry())
    await catalog_api.client.put(
        f"{MEALS}/fl_1", json=entry(quantity=200) | {"client_id": None}, headers=headers
    )

    replay = await log(catalog_api, headers, entry())  # the same key: a lost answer, retried
    again = await log(catalog_api, headers, entry(), key="another-key")  # the same entry, a new key

    assert first.status_code == 201
    assert replay.status_code == 201  # the first answer's status
    assert again.status_code == 200
    assert replay.json()["quantity"] == again.json()["quantity"] == 200  # the edit stands


async def test_the_idempotency_key_is_required_and_bound_to_its_body(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)

    missing = await catalog_api.client.post(MEALS, json=entry(), headers=headers)
    first = await log(catalog_api, headers, entry(), key="k1")
    reused = await log(catalog_api, headers, entry(client_id="fl_2"), key="k1")

    assert missing.status_code == 422
    assert first.status_code == 201
    assert (reused.status_code, error_code(reused)) == (422, "idempotency_key_reused")


async def test_edit_delete_and_unknown_food(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    await log(catalog_api, headers, entry())
    edit = entry(portion_id="cube", quantity=2)
    del edit["client_id"]

    edited = await catalog_api.client.put(f"{MEALS}/fl_1", json=edit, headers=headers)
    created = await catalog_api.client.put(f"{MEALS}/fl_9", json=edit, headers=headers)
    unknown_food = await log(catalog_api, headers, entry(client_id="x", food_id="no_such_food"))
    unknown_portion = await log(catalog_api, headers, entry(client_id="y", portion_id="bowl_xl"))
    deleted = await catalog_api.client.delete(f"{MEALS}/fl_1", headers=headers)
    deleted_again = await catalog_api.client.delete(f"{MEALS}/fl_1", headers=headers)

    assert (edited.status_code, edited.json()["grams"]) == (200, 32.0)
    assert created.status_code == 201
    assert "food_id" in unknown_food.json()["error"]["fields"]
    assert "portion_id" in unknown_portion.json()["error"]["fields"]
    assert (deleted.status_code, deleted_again.status_code) == (204, 204)


async def test_a_day_range_is_bounded(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)

    half = await catalog_api.client.get(MEALS, params={"from": "2026-01-01"}, headers=headers)
    half_water = await catalog_api.client.get(WATER, params={"to": "2026-01-01"}, headers=headers)
    too_long = await catalog_api.client.get(
        MEALS, params={"from": "2026-01-01", "to": "2026-03-01"}, headers=headers
    )

    assert list(half.json()["error"]["fields"]) == ["date"]
    assert list(half_water.json()["error"]["fields"]) == ["date"]
    assert too_long.status_code == 422


async def test_water(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    url = WATER

    saved = await catalog_api.client.put(
        f"{url}/2026-12-03", json={"glass_ml": 250, "glasses": 6}, headers=headers
    )
    await catalog_api.client.put(f"{url}/2026-12-03", json={"glass_ml": 250, "glasses": 7}, headers=headers)
    listed = await catalog_api.client.get(
        url, params={"from": "2026-12-01", "to": "2026-12-03"}, headers=headers
    )
    summary = await catalog_api.client.get(
        "/api/v1/nutrition/summary", params={"date": "2026-12-03"}, headers=headers
    )

    day = saved.json()
    assert day.pop("updated_at") < listed.json()[0]["updated_at"]
    assert day == {"day": "2026-12-03", "glass_ml": 250, "glasses": 6, "water_ml": 1500}
    assert [day["glasses"] for day in listed.json()] == [7]
    assert summary.json()["water_ml"] == 1750


async def pages(api: Api, headers: dict[str, str], url: str, limit: int) -> list[list[dict[str, Any]]]:
    """The whole list without dates, page by page."""
    found: list[list[dict[str, Any]]] = []
    cursor: dict[str, str] = {}
    while True:
        response = await api.client.get(url, params={"limit": limit, **cursor}, headers=headers)
        assert response.status_code == 200, response.text
        page = response.json()
        assert set(page) == {"items", "next_cursor"}
        found.append(page["items"])
        if page["next_cursor"] is None:
            return found
        cursor = {"cursor": page["next_cursor"]}


async def test_the_food_log_without_dates_pages_the_whole_log(catalog_api: Api) -> None:
    """Five entries of one day, so pages split inside it, and one from years before."""
    headers = await signed_in(catalog_api)
    await log(catalog_api, headers, entry(client_id="old", eaten_on="2021-02-03"))
    for n in range(5):
        await log(catalog_api, headers, entry(client_id=f"fl_{n}"))

    found = await pages(catalog_api, headers, MEALS, 2)

    assert [len(page) for page in found] == [2, 2, 2]
    rows = [row for page in found for row in page]
    assert {row["client_id"] for row in rows} == {"old", *(f"fl_{n}" for n in range(5))}
    assert rows[-1]["client_id"] == "old"
    by_day = await catalog_api.client.get(MEALS, params={"date": "2026-12-03"}, headers=headers)
    assert set(by_day.json()) == {"items", "day_totals", "estimate"}
    by_id = {row["client_id"]: row for row in by_day.json()["items"]}
    assert {row["client_id"]: row for row in rows[:-1]} == by_id


async def test_water_without_dates_pages_the_whole_log(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    days = ["2021-02-03", "2026-12-01", "2026-12-02"]
    for day in days:
        await catalog_api.client.put(f"{WATER}/{day}", json={"glass_ml": 250, "glasses": 6}, headers=headers)

    found = await pages(catalog_api, headers, WATER, 2)

    assert [[row["day"] for row in page] for page in found] == [["2026-12-02", "2026-12-01"], ["2021-02-03"]]
    dated = await catalog_api.client.get(
        WATER, params={"from": "2026-12-01", "to": "2026-12-02"}, headers=headers
    )
    assert dated.json() == found[0][::-1]  # with dates: a plain list, oldest first


async def test_the_whole_logs_are_only_the_callers(catalog_api: Api) -> None:
    asha = await signed_in(catalog_api)
    ravi = await signed_in(catalog_api, "ravi@example.com")
    await log(catalog_api, asha, entry())
    await catalog_api.client.put(f"{WATER}/2026-12-01", json={"glass_ml": 250, "glasses": 6}, headers=asha)

    for url in (MEALS, WATER):
        assert await pages(catalog_api, ravi, url, 50) == [[]]
        assert [len(page) for page in await pages(catalog_api, asha, url, 50)] == [1]


async def test_updated_at_moves_with_every_meal_edit_and_not_with_a_repeated_post(catalog_api: Api) -> None:
    headers = await signed_in(catalog_api)
    edit = entry(quantity=50)
    del edit["client_id"]

    created = (await log(catalog_api, headers, entry())).json()
    repeated = (await log(catalog_api, headers, entry(quantity=70), key="another-key")).json()
    edited = (await catalog_api.client.put(f"{MEALS}/fl_1", json=edit, headers=headers)).json()
    again = (await catalog_api.client.put(f"{MEALS}/fl_1", json=edit, headers=headers)).json()

    assert repeated == created
    assert created["updated_at"] < edited["updated_at"] < again["updated_at"]
    assert (await pages(catalog_api, headers, MEALS, 50)) == [[again]]


async def test_another_persons_log_is_never_seen_or_changed(catalog_api: Api) -> None:
    asha = await signed_in(catalog_api)
    ravi = await signed_in(catalog_api, "ravi@example.com")
    await log(catalog_api, asha, entry())

    await catalog_api.client.delete(f"{MEALS}/fl_1", headers=ravi)
    ravis = (await catalog_api.client.get(MEALS, params={"date": "2026-12-03"}, headers=ravi)).json()

    assert ravis["items"] == []
    ashas = (await catalog_api.client.get(MEALS, params={"date": "2026-12-03"}, headers=asha)).json()
    assert [item["client_id"] for item in ashas["items"]] == ["fl_1"]


# --- measurements ---

MEASUREMENTS = "/api/v1/measurements"


async def measure(api: Api, headers: dict[str, str], body: dict[str, Any], key: str) -> Any:
    return await api.client.post(MEASUREMENTS, json=body, headers=headers | {"Idempotency-Key": key})


async def test_a_measurement_day_merges_only_the_fields_sent(api: Api) -> None:
    headers = await signed_in(api)

    created = await measure(api, headers, {"measured_on": "2026-12-03", "weight_kg": 75.44}, "m1")
    merged = await measure(api, headers, {"measured_on": "2026-12-03", "waist_cm": 81.5}, "m2")
    cleared = await measure(api, headers, {"measured_on": "2026-12-03", "weight_kg": None}, "m3")
    empty = await measure(api, headers, {"measured_on": "2026-12-04"}, "m4")
    all_null = await measure(api, headers, {"measured_on": "2026-12-04", "weight_kg": None}, "m6")
    out_of_range = await measure(api, headers, {"measured_on": "2026-12-04", "weight_kg": 900}, "m5")

    assert (created.status_code, created.json()["weight_kg"]) == (201, 75.44)
    assert merged.status_code == 200
    assert created.json()["updated_at"] < merged.json()["updated_at"] < cleared.json()["updated_at"]
    listed = (await api.client.get(MEASUREMENTS, headers=headers)).json()["items"]
    assert listed == [cleared.json()]
    assert (merged.json()["weight_kg"], merged.json()["waist_cm"]) == (75.44, 81.5)
    assert (cleared.json()["weight_kg"], cleared.json()["waist_cm"]) == (None, 81.5)
    assert empty.status_code == 422
    assert all_null.status_code == 422
    assert out_of_range.status_code == 422


async def test_measurements_page_newest_first_and_delete(api: Api) -> None:
    headers = await signed_in(api)
    for day in ("2026-11-01", "2026-11-08", "2026-11-15"):
        await measure(api, headers, {"measured_on": day, "weight_kg": 75}, day)
    other = await signed_in(api, "ravi@example.com")

    first = (await api.client.get(MEASUREMENTS, params={"limit": 2}, headers=headers)).json()
    rest = await api.client.get(
        MEASUREMENTS, params={"limit": 2, "cursor": first["next_cursor"]}, headers=headers
    )
    await api.client.delete(f"{MEASUREMENTS}/2026-11-01", headers=other)
    deleted = await api.client.delete(f"{MEASUREMENTS}/2026-11-08", headers=headers)
    ravis = (await api.client.get(MEASUREMENTS, headers=other)).json()

    assert [m["measured_on"] for m in first["items"]] == ["2026-11-15", "2026-11-08"]
    assert [m["measured_on"] for m in rest.json()["items"]] == ["2026-11-01"]
    assert deleted.status_code == 204
    assert ravis["items"] == []
    left = (await api.client.get(MEASUREMENTS, headers=headers)).json()
    assert [m["measured_on"] for m in left["items"]] == ["2026-11-15", "2026-11-01"]
