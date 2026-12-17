"""Public catalogue reads (API.md §6, §7, §10): mapping tests (spec §30), filters, search, pagination, Hindi,
ETag, drafts and premium bodies."""

from collections import defaultdict
from dataclasses import replace
from typing import Any

import pytest
from sqlalchemy import func, select, update

from app.models.catalogue import Exercise, MuscleGroup
from app.seed.load import load_catalogue
from app.seed.read import SeedData
from app.services.catalogue import BODY_FORMAT
from tests.conftest import Api
from tests.helpers import bearer, error_code, plan_limits_on, premium_plan, sign_up

pytestmark = pytest.mark.integration

HINDI = {"Accept-Language": "hi-IN,hi;q=0.9,en;q=0.8"}


async def get(api: Api, path: str, **params: Any) -> Any:
    response = await api.client.get(path, params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def ids(api: Api, path: str, **params: Any) -> list[str]:
    body = await get(api, path, limit=500, **params)
    return [item["id"] for item in body["items"]]


# --- mapping tests (spec §30) ---


async def test_every_muscle_lists_exactly_its_mapped_exercises(catalog_api: Api, seed_data: SeedData) -> None:
    expected: defaultdict[str, dict[str, str]] = defaultdict(dict)
    for mapping in seed_data.exercise_muscles:
        expected[mapping.muscle_id][mapping.exercise_id] = mapping.role

    for muscle in seed_data.muscles:
        body = await get(catalog_api, f"/api/v1/muscles/{muscle.id}/exercises", limit=500)
        assert {item["id"]: item["role"] for item in body["items"]} == expected[muscle.id], muscle.id
        assert body["total"] == len(expected[muscle.id])


async def test_every_exercise_has_a_primary_muscle(catalog_api: Api) -> None:
    body = await get(catalog_api, "/api/v1/exercises", limit=500)

    assert body["items"]
    assert all(item["primary_muscles"] for item in body["items"])


# --- muscles, small lists ---


async def test_muscle_detail_has_related_ids(catalog_api: Api) -> None:
    body = await get(catalog_api, "/api/v1/muscles/biceps_long_head")

    assert body["group"] == "arms"
    assert body["related"]


async def test_muscle_filters(catalog_api: Api) -> None:
    chest = await ids(catalog_api, "/api/v1/muscles", group="chest")
    back_view = await ids(catalog_api, "/api/v1/muscles", view="back")
    found = await ids(catalog_api, "/api/v1/muscles", q="upper chest")

    assert "pectoralis_major_clavicular" in chest
    assert "pectoralis_major_clavicular" not in back_view
    assert found[0] == "pectoralis_major_clavicular"


async def test_small_lists(catalog_api: Api, seed_data: SeedData) -> None:
    groups = await get(catalog_api, "/api/v1/muscle-groups")
    equipment = await get(catalog_api, "/api/v1/equipment")
    categories = await get(catalog_api, "/api/v1/workout-categories")

    assert [group["id"] for group in groups] == [
        group.id for group in sorted(seed_data.groups, key=lambda g: g.order)
    ]
    assert [row["id"] for row in equipment] == [row.id for row in seed_data.equipment]
    assert [row["id"] for row in categories] == [row.id for row in seed_data.categories]


async def test_muscle_and_exercise_lists_keep_the_files_order(catalog_api: Api, seed_data: SeedData) -> None:
    assert await ids(catalog_api, "/api/v1/muscles") == [row.id for row in seed_data.muscles]
    assert await ids(catalog_api, "/api/v1/exercises") == [row.id for row in seed_data.exercises]


# --- exercises ---


@pytest.mark.parametrize(
    ("params", "member", "outsider"),
    [
        ({"muscle": "biceps_long_head"}, "barbell_curl", "flat_bench_press"),
        ({"group": "chest"}, "flat_bench_press", "barbell_curl"),
        ({"equipment": "pull_up_bar"}, "pull_up", "flat_bench_press"),
        ({"difficulty": "beginner"}, "barbell_curl", "flat_bench_press"),
        ({"category": "chest"}, "flat_bench_press", "barbell_curl"),
        ({"type": "isolation"}, "barbell_curl", "flat_bench_press"),
    ],
)
async def test_exercise_filters(catalog_api: Api, params: dict[str, str], member: str, outsider: str) -> None:
    found = await ids(catalog_api, "/api/v1/exercises", **params)

    assert member in found
    assert outsider not in found


@pytest.mark.parametrize("q", ["bench", "Bench Press", "bensh press", "bech"])
async def test_search_finds_bench_press_even_with_a_typo(catalog_api: Api, q: str) -> None:
    assert "flat_bench_press" in await ids(catalog_api, "/api/v1/exercises/search", q=q)
    assert "flat_bench_press" in await ids(catalog_api, "/api/v1/exercises", q=q)


async def test_search_in_hindi(catalog_api: Api) -> None:
    assert "flat_bench_press" in await ids(catalog_api, "/api/v1/exercises", q="बेंच")


async def test_pages_are_stable_and_complete(catalog_api: Api) -> None:
    everything = await ids(catalog_api, "/api/v1/exercises")
    walked: list[str] = []
    cursor = None
    while True:
        params: dict[str, Any] = {"limit": 10} | ({"cursor": cursor} if cursor else {})
        body = await get(catalog_api, "/api/v1/exercises", **params)
        assert body["total"] == len(everything)
        walked += [item["id"] for item in body["items"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break

    assert walked == everything


async def test_a_bad_cursor_or_limit_is_a_field_error(catalog_api: Api) -> None:
    bad_cursor = await catalog_api.client.get("/api/v1/exercises", params={"cursor": "nope!"})
    non_ascii = await catalog_api.client.get("/api/v1/exercises", params={"cursor": "\u0080"})  # was a 500
    too_many = await catalog_api.client.get("/api/v1/exercises", params={"limit": 501})

    assert bad_cursor.status_code == non_ascii.status_code == too_many.status_code == 422
    assert non_ascii.json()["error"]["fields"] == bad_cursor.json()["error"]["fields"]
    assert bad_cursor.json()["error"]["fields"] == {"cursor": {"key": "errors.field_invalid", "params": {}}}
    assert too_many.json()["error"]["fields"] == {
        "limit": {"key": "errors.too_large", "params": {"max": 500}}
    }


async def test_exercise_detail(catalog_api: Api) -> None:
    body = await get(catalog_api, "/api/v1/exercises/flat_bench_press")

    assert body["equipment_ids"] == ["barbell", "bench"]
    assert {"id": "pectoralis_major_sternal", "role": "primary"} in body["muscles"]
    # No invented media: both slots pending, no URLs.
    assert body["media"] == {
        "image": {"status": "pending", "url": None},
        "video": {"status": "pending", "url": None},
    }
    assert body["thumbnail_url"] is None
    assert "decline_bench_press" in body["similar"]
    assert "flat_bench_press" not in body["similar"]


async def test_unknown_ids_are_404(catalog_api: Api) -> None:
    for path in (
        "/api/v1/exercises/no_such",
        "/api/v1/muscles/no_such",
        "/api/v1/muscles/no_such/exercises",
        "/api/v1/programs/no_such",
        "/api/v1/nutrition/foods/no_such",
    ):
        response = await catalog_api.client.get(path)
        assert (response.status_code, error_code(response)) == (404, "not_found"), path


async def test_drafts_and_archived_exercises_are_never_returned(catalog_api: Api) -> None:
    async with catalog_api.db() as db:
        await db.execute(update(Exercise).where(Exercise.key == "barbell_curl").values(status="draft"))
        await db.execute(update(Exercise).where(Exercise.key == "hammer_curl").values(archived_at=func.now()))
        await db.commit()

    listed = await ids(catalog_api, "/api/v1/exercises")
    for_muscle = await ids(catalog_api, "/api/v1/muscles/biceps_long_head/exercises")
    detail = await catalog_api.client.get("/api/v1/exercises/barbell_curl")
    snapshot = await get(catalog_api, "/api/v1/catalog")

    assert "barbell_curl" not in listed
    assert "hammer_curl" not in listed
    assert "barbell_curl" not in for_muscle
    assert detail.status_code == 404
    hidden = {"barbell_curl", "hammer_curl"}
    assert hidden.isdisjoint(row["id"] for row in snapshot["exercises"])
    assert hidden.isdisjoint(row["exercise_id"] for row in snapshot["exercise_muscles"])
    assert "flat_bench_press" in {row["id"] for row in snapshot["exercises"]}


async def test_muscles_of_an_archived_group_are_hidden_like_the_group(
    catalog_api: Api, seed_data: SeedData
) -> None:
    arms = {muscle.id for muscle in seed_data.muscles if muscle.group == "arms"}
    group = update(MuscleGroup).where(MuscleGroup.key == "arms")
    async with catalog_api.db() as db:
        await db.execute(group.values(archived_at=func.now()))
        await db.commit()
    try:
        snapshot = await get(catalog_api, "/api/v1/catalog")
        listed = await get(catalog_api, "/api/v1/muscles", limit=500)
        detail = await catalog_api.client.get("/api/v1/muscles/biceps_long_head")
        exercises = await get(catalog_api, "/api/v1/exercises", limit=500)
        curl = await get(catalog_api, "/api/v1/exercises/concentration_curl")
        chest_work = await get(catalog_api, "/api/v1/muscles/pectoralis_major_sternal/exercises", limit=500)
        by_hidden_muscle = await ids(catalog_api, "/api/v1/exercises", muscle="biceps_long_head")
        by_hidden_group = await ids(catalog_api, "/api/v1/exercises", group="arms")
    finally:
        async with catalog_api.db() as db:  # the seed doesn't un-archive a group
            await db.execute(group.values(archived_at=None))
            await db.commit()

    assert {"biceps_long_head", "brachialis"} <= arms
    assert "arms" not in {row["id"] for row in snapshot["muscle_groups"]}
    for body in (snapshot, listed, exercises, curl, chest_work):
        assert arms.isdisjoint(strings_in(body))
    assert (curl["muscles"], curl["primary_muscles"]) == ([], [])
    assert detail.status_code == 404
    assert by_hidden_muscle == by_hidden_group == []


def strings_in(body: Any) -> set[str]:
    """Every string anywhere in a JSON body."""
    if isinstance(body, str):
        return {body}
    values = body.values() if isinstance(body, dict) else body if isinstance(body, list) else []
    return set().union(*map(strings_in, values))


async def test_the_snapshot_language_is_lang_else_accept_language(catalog_api: Api) -> None:
    by_query = await catalog_api.client.get("/api/v1/catalog", params={"lang": "hi"})
    by_header = await catalog_api.client.get("/api/v1/catalog", headers=HINDI)
    query_wins = await catalog_api.client.get("/api/v1/catalog", params={"lang": "en"}, headers=HINDI)
    unknown = await catalog_api.client.get("/api/v1/catalog", params={"lang": "fr"})

    assert by_query.headers["ETag"] == by_header.headers["ETag"]
    assert by_query.json()["lang"] == "hi"
    assert query_wins.json()["lang"] == "en"
    assert (unknown.status_code, error_code(unknown)) == (422, "validation_failed")


# --- Hindi ---


async def test_hindi_with_english_fallback_per_field(catalog_api: Api) -> None:
    async with catalog_api.db() as db:
        exercise = await db.scalar(select(Exercise).where(Exercise.key == "flat_bench_press"))
        assert exercise is not None
        english_description = exercise.description
        hindi = {k: v for k, v in exercise.i18n["hi"].items() if k != "description"}
        exercise.i18n = {"hi": hindi}
        await db.commit()

    english = await get(catalog_api, "/api/v1/exercises/flat_bench_press")
    response = await catalog_api.client.get("/api/v1/exercises/flat_bench_press", headers=HINDI)
    body = response.json()

    assert body["name"] == hindi["name"] != english["name"]
    assert body["description"] == english_description  # missing in the overlay → English
    assert body["recommended_sets"] == english["recommended_sets"]
    assert body["difficulty"] == "intermediate"  # enum values stay ids; the apps label them


async def test_hindi_reaches_nested_text(catalog_api: Api) -> None:
    program = (await catalog_api.client.get("/api/v1/programs/full_body_3day", headers=HINDI)).json()
    food = (await catalog_api.client.get("/api/v1/nutrition/foods/paneer", headers=HINDI)).json()

    assert program["routines"][0]["focus"] != "Full body"
    assert program["routines"][0]["name"] == "Full body A"  # names stay English (i18n README)
    assert food["display_name"] == "Paneer"
    assert food["portions"][-1]["label"] == "ग्राम"


# --- caching ---


async def test_etag_gives_304_until_the_catalogue_changes(catalog_api: Api, seed_data: SeedData) -> None:
    first = await catalog_api.client.get("/api/v1/exercises")
    etag = first.headers["ETag"]
    again = await catalog_api.client.get("/api/v1/exercises", headers={"If-None-Match": etag})
    hindi = await catalog_api.client.get("/api/v1/exercises", headers={**HINDI, "If-None-Match": etag})

    assert first.headers["Cache-Control"] == "public, max-age=300"
    assert "Accept-Language" in first.headers["Vary"]
    assert (again.status_code, again.content) == (304, b"")
    assert again.headers["ETag"] == etag
    assert hindi.status_code == 200  # another language is another ETag

    async with catalog_api.db() as db:
        await db.execute(update(Exercise).where(Exercise.key == "plank").values(name="Changed"))
        await db.commit()
    async with catalog_api.app.state.engine.begin() as conn:
        await load_catalogue(conn, seed_data)  # puts the name back and bumps the version

    after = await catalog_api.client.get("/api/v1/exercises", headers={"If-None-Match": etag})
    assert after.status_code == 200
    assert after.headers["ETag"] != etag


@pytest.mark.parametrize("lang", ["en", "hi"])
async def test_a_new_group_icon_label_changes_the_snapshot_and_its_etag(
    catalog_api: Api, seed_data: SeedData, lang: str
) -> None:
    async def snapshot(etag: str = "") -> Any:
        url = f"/api/v1/catalog?lang={lang}"
        return await catalog_api.client.get(url, headers={"If-None-Match": etag})

    before = await snapshot()
    chest, *others = seed_data.groups
    overlay = seed_data.hindi["muscle_groups"]
    changed = replace(
        seed_data,
        groups=[chest.model_copy(update={"icon_label": "New label"}), *others],
        hindi=seed_data.hindi
        | {"muscle_groups": overlay | {"chest": overlay["chest"] | {"icon_label": "नया लेबल"}}},
    )
    async with catalog_api.app.state.engine.begin() as conn:
        await load_catalogue(conn, changed)

    after = await snapshot(before.headers["ETag"])

    assert after.status_code == 200
    label = {"en": "New label", "hi": "नया लेबल"}[lang]
    assert after.json()["muscle_groups"][0]["icon_label"] == label
    assert after.json()["muscle_groups"][0]["icon"] == chest.icon  # English in both languages


async def test_a_new_body_format_changes_the_etag(catalog_api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    """New fields at the same catalogue version: no 304 and no cached copy in the old shape."""
    before = await catalog_api.client.get("/api/v1/catalog")
    monkeypatch.setattr("app.services.catalogue.BODY_FORMAT", BODY_FORMAT + 1)

    after = await catalog_api.client.get("/api/v1/catalog", headers={"If-None-Match": before.headers["ETag"]})

    assert after.status_code == 200


async def test_bodies_are_gzipped_for_callers_that_accept_it(catalog_api: Api) -> None:
    plain = await catalog_api.client.get("/api/v1/catalog", headers={"Accept-Encoding": "identity"})
    zipped = await catalog_api.client.get("/api/v1/catalog", headers={"Accept-Encoding": "gzip"})
    refused = await catalog_api.client.get("/api/v1/catalog", headers={"Accept-Encoding": "gzip;q=0"})
    again = await catalog_api.client.get(
        "/api/v1/catalog", headers={"Accept-Encoding": "gzip", "If-None-Match": zipped.headers["ETag"]}
    )

    assert "Content-Encoding" not in plain.headers
    assert "Content-Encoding" not in refused.headers
    assert zipped.headers["Content-Encoding"] == "gzip"
    assert int(zipped.headers["Content-Length"]) * 4 < int(plain.headers["Content-Length"])
    assert zipped.json() == plain.json()  # httpx decodes it
    assert zipped.headers["ETag"] == plain.headers["ETag"]
    assert (again.status_code, again.content) == (304, b"")
    for response in (plain, zipped, again):
        assert {"Accept-Language", "Accept-Encoding"} <= set(response.headers["Vary"].split(", "))


async def test_unknown_query_parameters_make_no_new_cache_entries(catalog_api: Api) -> None:
    cache = catalog_api.app.state.cache
    first = await catalog_api.client.get("/api/v1/exercises?junk=1")
    entries = await cache.dbsize()
    second = await catalog_api.client.get("/api/v1/exercises?junk=2")
    plain = await catalog_api.client.get("/api/v1/exercises")

    assert first.headers["ETag"] == second.headers["ETag"] == plain.headers["ETag"]
    assert await cache.dbsize() == entries == 1


async def test_free_text_searches_are_not_cached(catalog_api: Api) -> None:
    response = await catalog_api.client.get("/api/v1/exercises/search", params={"q": "bench"})

    assert response.status_code == 200
    assert "ETag" in response.headers  # a repeat can still get its 304
    assert await catalog_api.app.state.cache.dbsize() == 0


async def test_if_none_match_star_is_not_a_match(catalog_api: Api) -> None:
    star = {"If-None-Match": "*"}
    missing = await catalog_api.client.get("/api/v1/exercises/no_such_exercise", headers=star)
    present = await catalog_api.client.get("/api/v1/exercises/plank", headers=star)

    assert missing.status_code == 404
    assert present.status_code == 200


@pytest.mark.parametrize(
    ("path", "params", "field"),
    [
        ("/api/v1/exercises", {"q": "bench\x00press"}, "q"),
        ("/api/v1/exercises/search", {"q": "\x00"}, "q"),
        ("/api/v1/exercises", {"muscle": "a" * 65}, "muscle"),
        ("/api/v1/exercises", {"equipment": "Bar Bell"}, "equipment"),
        ("/api/v1/programs", {"level": "x" * 65}, "level"),
        ("/api/v1/nutrition/foods", {"category": "grain\x00"}, "category"),
        ("/api/v1/exercises", {"cursor": "o:999999999999"}, "cursor"),
    ],
)
async def test_bad_catalogue_parameters_are_422(
    catalog_api: Api, path: str, params: dict[str, str], field: str
) -> None:
    response = await catalog_api.client.get(path, params=params)

    assert response.status_code == 422
    assert field in response.json()["error"]["fields"]


async def test_a_nul_in_a_catalogue_id_is_422_not_a_server_error(catalog_api: Api) -> None:
    response = await catalog_api.client.get("/api/v1/exercises/plank%00")

    assert response.status_code == 422


async def test_catalog_meta(catalog_api: Api) -> None:
    body = await get(catalog_api, "/api/v1/meta/catalog")

    assert body["catalog_version"] >= 1
    assert body["i18n_reviewed"] is False


# --- programs ---


async def test_programs_list_premium_ones_marked(catalog_api: Api, seed_data: SeedData) -> None:
    body = await get(catalog_api, "/api/v1/programs", limit=500)
    premium = await ids(catalog_api, "/api/v1/programs", access="premium")

    assert body["total"] == len(seed_data.programs)
    assert set(premium) == {program.id for program in seed_data.programs if program.access == "premium"}


async def test_a_free_program_body_is_public(catalog_api: Api) -> None:
    body = await get(catalog_api, "/api/v1/programs/full_body_3day")

    assert [day["day"] for day in body["schedule"]] == ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    assert body["schedule"][0]["routine_id"] == "fb_a"
    assert body["routines"][0]["exercises"][0]["exercise_id"] == "barbell_squat"


async def test_without_plan_limits_a_premium_body_is_open_but_never_shared_cached(catalog_api: Api) -> None:
    """Private also now: a shared cache could still hand the body out after the limits go on."""
    url = "/api/v1/programs/ppl_6day"
    tokens = (await sign_up(catalog_api, "asha@example.com"))["tokens"]

    signed_out = await catalog_api.client.get(url)
    signed_in = await catalog_api.client.get(url, headers=bearer(tokens))
    unchanged = await catalog_api.client.get(url, headers={"If-None-Match": signed_out.headers["ETag"]})

    assert [r.status_code for r in (signed_out, signed_in, unchanged)] == [200, 200, 304]
    assert {r.headers["Cache-Control"] for r in (signed_out, signed_in, unchanged)} == {
        "private, max-age=300"
    }
    assert signed_out.json()["access"] == "premium"  # still marked


async def test_a_body_read_without_limits_is_refused_once_they_are_on(catalog_api: Api) -> None:
    url = "/api/v1/programs/ppl_6day"
    etag = (await catalog_api.client.get(url)).headers["ETag"]

    await plan_limits_on(catalog_api)
    response = await catalog_api.client.get(url, headers={"If-None-Match": etag})

    assert (response.status_code, error_code(response)) == (401, "unauthenticated")


async def test_a_premium_program_body_needs_premium(catalog_api: Api) -> None:
    await plan_limits_on(catalog_api)
    anonymous = await catalog_api.client.get("/api/v1/programs/ppl_6day")
    tokens = (await sign_up(catalog_api, "asha@example.com"))["tokens"]
    free_member = await catalog_api.client.get("/api/v1/programs/ppl_6day", headers=bearer(tokens))

    assert (anonymous.status_code, error_code(anonymous)) == (401, "unauthenticated")
    assert (free_member.status_code, error_code(free_member)) == (403, "premium_required")


async def test_a_premium_body_needs_premium_even_with_an_etag(catalog_api: Api) -> None:
    await plan_limits_on(catalog_api)
    response = await catalog_api.client.get("/api/v1/programs/ppl_6day", headers={"If-None-Match": '"any"'})

    assert (response.status_code, error_code(response)) == (401, "unauthenticated")


async def test_a_premium_body_is_never_shared_cached(
    catalog_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    await plan_limits_on(catalog_api)
    monkeypatch.setattr("app.services.users.plan_of", premium_plan)
    tokens = (await sign_up(catalog_api, "asha@example.com"))["tokens"]

    response = await catalog_api.client.get("/api/v1/programs/ppl_6day", headers=bearer(tokens))

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "private, max-age=300"


# --- nutrition ---


async def test_food_search_and_filters(catalog_api: Api, seed_data: SeedData) -> None:
    vegan = await ids(catalog_api, "/api/v1/nutrition/foods", diet="vegan")
    found = await ids(catalog_api, "/api/v1/nutrition/foods", q="paneer")
    misspelt = await ids(catalog_api, "/api/v1/nutrition/foods", q="panir")
    paneer = await get(catalog_api, "/api/v1/nutrition/foods/paneer")

    assert set(vegan) == {food.id for food in seed_data.foods if "vegan" in food.diet_tags}
    assert found[:2] == ["paneer", "palak_paneer"]
    assert "paneer" in misspelt[:2]  # "nariyal pani" (coconut water) is as close to this misspelling
    assert paneer["estimate"] is True
    assert paneer["per_100g"]["kcal"] == 325
    assert [portion["id"] for portion in paneer["portions"]] == ["cube", "katori", "g"]


async def test_meal_plans_are_labelled_samples(catalog_api: Api, seed_data: SeedData) -> None:
    plans = await get(catalog_api, "/api/v1/nutrition/meal-plans")

    assert len(plans) == len(seed_data.meal_plans)
    assert all(plan["sample"] for plan in plans)
    veg_day = next(plan for plan in plans if plan["id"] == "veg_day")
    assert list(veg_day["meals"]) == ["breakfast", "lunch", "snack", "dinner"]
    assert veg_day["meals"]["breakfast"][0] == {"food_id": "oats_dry", "portion_id": "g", "quantity": 50}
