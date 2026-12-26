"""Admin catalogue: exercises, mapping, muscles and groups, programs, foods, featured (API.md §19)."""

import asyncio
from datetime import date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text

from app.seed.load import load_catalogue
from app.seed.read import SeedData
from tests.admin.helpers import audit_actions, staff
from tests.conftest import Api

pytestmark = pytest.mark.integration

ADMIN = "/api/v1/admin"
TODAY = date.today()


def exercise_body(**changes: Any) -> dict[str, Any]:
    body = {
        "name": "Cable Fly Low",
        "slug": "cable-fly-low",
        "category": "chest",
        "difficulty": "beginner",
        "exercise_type": "isolation",
        "equipment_ids": ["cable"],
        "description": "A low-to-high cable fly.",
        "starting_position": "Stand between the cables.",
        "movement_steps": ["Bring the handles up and together."],
        "breathing": "Breathe out as you lift.",
        "safety": ["Keep a soft bend in the elbows."],
        "recommended_sets": "3",
        "recommended_reps": "12-15",
        "recommended_rest": "60 s",
    }
    return body | changes


def program_body(**changes: Any) -> dict[str, Any]:
    body = {
        "name": "Two Day Starter",
        "category_id": "full_body",
        "level": "beginner",
        "weeks": 4,
        "days_per_week": 2,
        "access": "free",
        "description": "Two short days.",
        "routines": [
            {
                "id": "two_day_starter_r1",
                "name": "Day A",
                "focus": "Full body",
                "exercises": [{"exercise_id": "flat_bench_press", "sets": 3, "reps": "8-10", "rest_s": 90}],
            }
        ],
        "schedule": [
            {"day": "mon", "routine_id": "two_day_starter_r1"},
            {"day": "thu", "routine_id": "two_day_starter_r1"},
        ],
    }
    return body | changes


def food_body(**changes: Any) -> dict[str, Any]:
    body = {
        "display_name": "Sprouts Chaat",
        "category": "snack",
        "state": "cooked",
        "kcal": 120,
        "protein_g": 8,
        "carbs_g": 18,
        "fat_g": 2,
        "portions": [{"label": "1 bowl", "grams": 150}],
        "diet_tags": ["veg", "vegan"],
        "source": "admin estimate",
    }
    return body | changes


def featured_body(**changes: Any) -> dict[str, Any]:
    body = {
        "slot": "explore_exercise",
        "item_id": "flat_bench_press",
        "start": str(TODAY + timedelta(days=30)),
        "end": str(TODAY + timedelta(days=36)),
    }
    return body | changes


def reason(response: Any) -> str:
    assert response.status_code == 409, response.text
    return str(response.json()["error"]["details"]["reason"])


# --- exercises ---


async def test_an_exercise_goes_from_draft_to_published_and_phones_see_it(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    version = (await api.client.get("/api/v1/meta/catalog")).json()["catalog_version"]

    created = await api.client.post(f"{ADMIN}/exercises", headers=editor, json=exercise_body())
    no_muscle = await api.client.post(f"{ADMIN}/exercises/cable_fly_low/publish", headers=editor)
    mapped = await api.client.put(
        f"{ADMIN}/mapping/cable_fly_low",
        headers=editor,
        json={"primary": ["pectoralis_major_sternal"], "secondary": []},
    )
    published = await api.client.post(f"{ADMIN}/exercises/cable_fly_low/publish", headers=editor)

    assert created.status_code == 201
    assert created.json()["status"] == "draft"
    assert reason(no_muscle) == "no_primary_muscle"
    assert mapped.json() == {"primary": ["pectoralis_major_sternal"], "secondary": []}
    assert published.json()["status"] == "published"
    assert (await api.client.get("/api/v1/exercises/cable_fly_low")).status_code == 200
    assert (await api.client.get("/api/v1/meta/catalog")).json()["catalog_version"] == version + 3
    assert [row[0] for row in await audit_actions(api)] == [
        "exercise.create",
        "mapping.edit",
        "exercise.publish",
    ]


async def test_an_admin_exercise_goes_last_with_its_muscles_in_the_order_sent(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    muscles = {"primary": ["pectoralis_minor", "pectoralis_major_sternal"], "secondary": ["deltoid_anterior"]}

    await api.client.post(f"{ADMIN}/exercises", headers=editor, json=exercise_body())
    await api.client.put(f"{ADMIN}/mapping/cable_fly_low", headers=editor, json=muscles)
    await api.client.post(f"{ADMIN}/exercises/cable_fly_low/publish", headers=editor)
    snapshot = (await api.client.get("/api/v1/catalog")).json()

    assert snapshot["exercises"][-1]["id"] == "cable_fly_low"
    assert [row["muscle_id"] for row in snapshot["exercise_muscles"][-3:]] == [
        *muscles["primary"],
        *muscles["secondary"],
    ]


async def test_editing_a_seed_mapping_keeps_its_place_in_the_snapshot(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")

    def curl_rows(snapshot: dict[str, Any]) -> tuple[int, list[str]]:
        rows = snapshot["exercise_muscles"]
        places = [n for n, row in enumerate(rows) if row["exercise_id"] == "barbell_curl"]
        return places[0], [rows[n]["muscle_id"] for n in places]

    before = (await api.client.get("/api/v1/catalog")).json()
    saved = await api.client.put(
        f"{ADMIN}/mapping/barbell_curl",
        headers=editor,
        json={"primary": ["biceps_short_head", "biceps_long_head"], "secondary": ["brachialis"]},
    )
    after = (await api.client.get("/api/v1/catalog")).json()

    assert saved.status_code == 200
    first, _ = curl_rows(before)
    assert 0 < first < len(before["exercise_muscles"]) - 4
    assert curl_rows(after) == (first, ["biceps_short_head", "biceps_long_head", "brachialis"])


async def test_saving_a_mapping_again_and_again_doesnt_grow_the_positions(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    largest = text("SELECT max(position) FROM exercise_muscles")
    async with api.db() as db:
        before = await db.scalar(largest)
    bodies = [
        {"primary": ["pectoralis_major_sternal"], "secondary": ["deltoid_anterior", "triceps_long_head"]},
        {"primary": ["deltoid_anterior"], "secondary": ["triceps_lateral_head", "pectoralis_major_sternal"]},
    ]

    for n in range(20):
        saved = await api.client.put(f"{ADMIN}/mapping/flat_bench_press", headers=editor, json=bodies[n % 2])
        assert saved.status_code == 200
    async with api.db() as db:
        assert await db.scalar(largest) == before


async def test_publishing_needs_a_complete_exercise(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    await api.client.post(
        f"{ADMIN}/exercises", headers=editor, json=exercise_body(recommended_rest="a minute")
    )

    response = await api.client.post(f"{ADMIN}/exercises/cable_fly_low/publish", headers=editor)

    assert response.status_code == 422
    assert set(response.json()["error"]["fields"]) == {"recommended_rest"}
    assert await audit_actions(api) == [("exercise.create", "exercise", "cable_fly_low")]


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"name": "flat bench press"}, "name"),
        ({"slug": "flat-bench-press"}, "slug"),
        ({"slug": "Not A Slug"}, "slug"),
        ({"equipment_ids": ["no_such_thing"]}, "equipment_ids"),
        ({"difficulty": ""}, "difficulty"),
    ],
)
async def test_exercise_names_and_slugs_are_unique(
    catalog_api: Api, changes: dict[str, Any], field: str
) -> None:
    editor = await staff(catalog_api, "content_editor")

    response = await catalog_api.client.post(
        f"{ADMIN}/exercises", headers=editor, json=exercise_body(**changes)
    )

    assert response.status_code == 422
    assert field in response.json()["error"]["fields"]


async def test_a_featured_exercise_cant_be_unpublished_or_deleted(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    await api.client.post(f"{ADMIN}/featured", headers=editor, json=featured_body())

    unpublish = await api.client.post(f"{ADMIN}/exercises/flat_bench_press/unpublish", headers=editor)
    delete = await api.client.delete(f"{ADMIN}/exercises/flat_bench_press", headers=editor)
    usage = await api.client.get(f"{ADMIN}/exercises/flat_bench_press/usage", headers=editor)

    assert reason(unpublish) == "featured"
    assert reason(delete) == "featured"
    assert usage.json()["featured"]["item_id"] == "flat_bench_press"
    assert usage.json()["any"] is True  # programs use it


async def test_an_exercise_in_a_program_cant_be_deleted_and_an_unused_one_goes(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    admin = await staff(api, "admin")  # content editors don't read the audit log (audit.view)
    await api.client.post(f"{ADMIN}/exercises", headers=editor, json=exercise_body())

    in_use = await api.client.delete(f"{ADMIN}/exercises/flat_bench_press", headers=editor)
    deleted = await api.client.delete(f"{ADMIN}/exercises/cable_fly_low", headers=editor)

    assert reason(in_use) == "in_use"
    assert deleted.status_code == 204
    assert (await api.client.get(f"{ADMIN}/exercises/cable_fly_low", headers=editor)).status_code == 404
    audit = (await api.client.get(f"{ADMIN}/audit", headers=admin)).json()["items"][0]
    assert (audit["action"], audit["target_name"]) == ("exercise.delete", "Cable Fly Low")


async def test_mapping_refuses_unknown_and_repeated_muscles(catalog_api: Api) -> None:
    editor = await staff(catalog_api, "content_editor")
    url = f"{ADMIN}/mapping/flat_bench_press"

    unknown = await catalog_api.client.put(
        url, headers=editor, json={"primary": ["no_such"], "secondary": []}
    )
    twice = await catalog_api.client.put(
        url,
        headers=editor,
        json={"primary": ["pectoralis_major_sternal"], "secondary": ["pectoralis_major_sternal"]},
    )
    empty = await catalog_api.client.put(url, headers=editor, json={"primary": [], "secondary": []})
    unknown_secondary = await catalog_api.client.put(
        url, headers=editor, json={"primary": ["pectoralis_major_sternal"], "secondary": ["no_such"]}
    )

    assert [r.status_code for r in (unknown, twice, empty)] == [422, 422, 422]
    assert set(unknown.json()["error"]["fields"]) == {"primary"}
    assert set(unknown_secondary.json()["error"]["fields"]) == {"secondary"}
    assert await audit_actions(catalog_api) == []


# --- muscles and groups ---


async def test_groups_are_created_renamed_and_only_empty_custom_ones_deleted(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")

    created = await api.client.post(
        f"{ADMIN}/muscle-groups", headers=editor, json={"name": "Grip", "order": 20}
    )
    taken = await api.client.post(
        f"{ADMIN}/muscle-groups", headers=editor, json={"name": "grip", "order": 21}
    )
    renamed = await api.client.patch(
        f"{ADMIN}/muscle-groups/grip", headers=editor, json={"name": "Grip work"}
    )
    builtin = await api.client.delete(f"{ADMIN}/muscle-groups/chest", headers=editor)
    deleted = await api.client.delete(f"{ADMIN}/muscle-groups/grip", headers=editor)

    assert created.json()["custom"] is True
    assert (created.json()["icon"], created.json()["icon_label"]) == (None, None)
    assert created.json()["muscles"] == 0
    assert taken.status_code == 422
    assert (renamed.json()["display_name"], renamed.json()["muscles"]) == ("Grip work", 0)
    assert reason(builtin) == "builtin_group"
    assert deleted.status_code == 204


async def test_groups_count_their_muscles(catalog_api: Api) -> None:
    editor = await staff(catalog_api, "content_editor")

    groups = (await catalog_api.client.get(f"{ADMIN}/muscle-groups", headers=editor)).json()
    chest = (
        await catalog_api.client.get(f"{ADMIN}/muscles", headers=editor, params={"group": "chest"})
    ).json()
    every = (await catalog_api.client.get(f"{ADMIN}/muscles", headers=editor, params={"limit": 1})).json()
    renamed = await catalog_api.client.patch(
        f"{ADMIN}/muscle-groups/chest", headers=editor, json={"name": "Chest"}
    )

    counts = {group["id"]: group["muscles"] for group in groups}
    assert counts["chest"] == chest["total"] > 0
    assert sum(counts.values()) == every["total"]
    assert renamed.json()["muscles"] == chest["total"]


async def test_muscle_edit_and_summary(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    muscle = (await api.client.get(f"{ADMIN}/muscles/pectoralis_major_sternal", headers=editor)).json()
    body = {
        k: muscle[k] or "" for k in ("display_name", "common_name", "group", "location", "primary_function")
    }

    self_related = await api.client.put(
        f"{ADMIN}/muscles/pectoralis_major_sternal",
        headers=editor,
        json=body | {"related": ["pectoralis_major_sternal"]},
    )
    saved = await api.client.put(
        f"{ADMIN}/muscles/pectoralis_major_sternal",
        headers=editor,
        json=body | {"location": "Upper chest wall"},
    )
    summary = (await api.client.get(f"{ADMIN}/muscles/summary", headers=editor)).json()

    assert self_related.status_code == 422
    assert saved.json()["location"] == "Upper chest wall"
    assert summary["pectoralis_major_sternal"]["exercises"] > 0


async def test_a_muscle_says_when_it_was_last_updated(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    url = f"{ADMIN}/muscles/pectoralis_minor"
    before = (await api.client.get(url, headers=editor)).json()
    keys = ("display_name", "common_name", "group", "location", "primary_function", "secondary_function")
    body = {k: before[k] or "" for k in keys} | {"related": before["related"]}

    saved = (await api.client.put(url, headers=editor, json=body | {"location": "Under the chest"})).json()
    listed = (await api.client.get(f"{ADMIN}/muscles", headers=editor, params={"limit": 500})).json()
    public = (await api.client.get("/api/v1/muscles/pectoralis_minor")).json()

    assert datetime.fromisoformat(saved["updated_at"]) > datetime.fromisoformat(before["updated_at"])
    assert {m["id"]: m["updated_at"] for m in listed["items"]}["pectoralis_minor"] == saved["updated_at"]
    assert "updated_at" not in public


# --- programs ---


async def test_a_program_is_created_with_estimates_and_published(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")

    created = await api.client.post(f"{ADMIN}/programs", headers=editor, json=program_body())
    published = await api.client.post(f"{ADMIN}/programs/two_day_starter/publish", headers=editor)

    bench = (await api.client.get(f"{ADMIN}/exercises/flat_bench_press", headers=editor)).json()
    assert created.status_code == 201, created.text
    assert created.json()["routines"][0]["estimated_minutes"] == 10  # 3 x (40 + 90) s → 10 min
    row = created.json()["routines"][0]["exercises"][0]
    assert (row["exercise_id"], row["name"], row["status"]) == (
        "flat_bench_press",
        bench["name"],
        "published",
    )
    assert published.json()["status"] == "published"
    assert (await api.client.get("/api/v1/programs/two_day_starter")).status_code == 200


async def test_a_program_with_a_draft_exercise_cant_be_published(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    await api.client.post(f"{ADMIN}/exercises", headers=editor, json=exercise_body())
    routine = program_body()["routines"][0] | {
        "exercises": [{"exercise_id": "cable_fly_low", "sets": 3, "reps": "12", "rest_s": 60}]
    }
    await api.client.post(f"{ADMIN}/programs", headers=editor, json=program_body(routines=[routine]))

    response = await api.client.post(f"{ADMIN}/programs/two_day_starter/publish", headers=editor)
    saved = (await api.client.get(f"{ADMIN}/programs/two_day_starter", headers=editor)).json()

    assert reason(response) == "draft_exercise"
    assert saved["routines"][0]["exercises"][0] == {
        "exercise_id": "cable_fly_low",
        "name": "Cable Fly Low",
        "status": "draft",
        "sets": 3,
        "reps": "12",
        "rest_s": 60,
        "notes": None,
    }


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"days_per_week": 3}, "schedule"),
        ({"weeks": 60}, "weeks"),
        ({"category_id": "no_such"}, "category_id"),
    ],
)
async def test_program_rules(catalog_api: Api, changes: dict[str, Any], field: str) -> None:
    editor = await staff(catalog_api, "content_editor")

    response = await catalog_api.client.post(
        f"{ADMIN}/programs", headers=editor, json=program_body(**changes)
    )

    assert response.status_code == 422
    assert field in response.json()["error"]["fields"]


# --- foods ---


async def test_a_food_is_created_edited_and_deleted(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")

    created = await api.client.post(f"{ADMIN}/foods", headers=editor, json=food_body())
    over = await api.client.put(
        f"{ADMIN}/foods/sprouts_chaat", headers=editor, json=food_body(protein_g=60, carbs_g=50)
    )
    deleted = await api.client.delete(f"{ADMIN}/foods/sprouts_chaat", headers=editor)

    assert created.status_code == 201
    assert created.json()["estimate"] is True
    assert "macros" in over.json()["error"]["fields"]
    assert deleted.status_code == 204
    actions = [row[0] for row in await audit_actions(api)]
    assert actions == ["food.create", "food.delete"]


async def test_a_food_name_is_taken_whatever_its_case_or_spaces(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    await api.client.post(f"{ADMIN}/foods", headers=editor, json=food_body())

    again = await api.client.post(
        f"{ADMIN}/foods", headers=editor, json=food_body(display_name=" sprouts CHAAT ")
    )
    renamed = await api.client.put(
        f"{ADMIN}/foods/paneer", headers=editor, json=food_body(display_name="SPROUTS chaat")
    )
    kept = await api.client.put(f"{ADMIN}/foods/sprouts_chaat", headers=editor, json=food_body(kcal=130))

    for response in (again, renamed):
        assert response.status_code == 422, response.text
        error = response.json()["error"]
        assert (error["code"], error["fields"]) == (
            "validation_failed",
            {"display_name": {"key": "errors.already_used", "params": {}}},
        )
    assert kept.status_code == 200, kept.text


async def test_a_featured_food_cant_be_deleted(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    await api.client.post(
        f"{ADMIN}/featured", headers=editor, json=featured_body(slot="nutrition_food", item_id="paneer")
    )

    response = await api.client.delete(f"{ADMIN}/foods/paneer", headers=editor)

    assert reason(response) == "featured"


# --- featured ---


async def test_featured_dates_never_overlap_and_undo_restores(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    first = (await api.client.post(f"{ADMIN}/featured", headers=editor, json=featured_body())).json()

    overlap = await api.client.post(
        f"{ADMIN}/featured", headers=editor, json=featured_body(item_id="deadlift")
    )
    removed = await api.client.delete(f"{ADMIN}/featured/{first['id']}", headers=editor)
    other = await api.client.post(f"{ADMIN}/featured", headers=editor, json=featured_body(item_id="deadlift"))
    clash = await api.client.post(
        f"{ADMIN}/featured/{first['id']}/restore", headers=editor, json=featured_body()
    )
    await api.client.delete(f"{ADMIN}/featured/{other.json()['id']}", headers=editor)
    restored = await api.client.post(
        f"{ADMIN}/featured/{first['id']}/restore", headers=editor, json=featured_body()
    )

    name = (await api.client.get(f"{ADMIN}/exercises/flat_bench_press", headers=editor)).json()["name"]
    assert reason(overlap) == "overlap"
    # The clashing entry with its item's name, so the dialog needs no list of every entry.
    assert overlap.json()["error"]["details"] == {
        "reason": "overlap",
        "clash": first["id"],
        "featured": first | {"item_name": name},
    }
    assert removed.json() == first
    assert reason(clash) == "undo_clash"
    assert clash.json()["error"]["details"]["featured"]["id"] == other.json()["id"]
    assert restored.json() == first


async def test_a_draft_cant_be_featured(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    await api.client.post(f"{ADMIN}/exercises", headers=editor, json=exercise_body())

    response = await api.client.post(
        f"{ADMIN}/featured", headers=editor, json=featured_body(item_id="cable_fly_low")
    )

    assert response.status_code == 422
    assert "item_id" in response.json()["error"]["fields"]


# --- deletes, keys and what a save keeps (review fixes, 2026-12-11) ---


async def unused_seed_key(api: Api, query: str) -> str:
    async with api.db() as db:
        key = await db.scalar(text(query))
    assert key, query
    return str(key)


UNUSED_EXERCISE = (
    "SELECT e.key FROM exercises e WHERE NOT EXISTS (SELECT 1 FROM workout_plan_exercises w"
    " WHERE w.exercise_id = e.id) AND NOT EXISTS (SELECT 1 FROM featured_items f WHERE f.item_key = e.key)"
    " ORDER BY e.key LIMIT 1"
)
UNFEATURED_FOOD = (
    "SELECT f.key FROM nutrition_foods f WHERE NOT EXISTS (SELECT 1 FROM featured_items x"
    " WHERE x.item_key = f.key) ORDER BY f.key LIMIT 1"
)
UNFEATURED_PROGRAM = (
    "SELECT p.key FROM workout_plans p WHERE p.kind = 'program'"
    " AND NOT EXISTS (SELECT 1 FROM featured_items x WHERE x.item_key = p.key) ORDER BY p.key LIMIT 1"
)


async def test_deleting_seeded_items_archives_them_and_the_seed_never_brings_them_back(
    edited_catalog: Api, seed_data: SeedData
) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    targets = {
        ("exercises", "exercises"): await unused_seed_key(api, UNUSED_EXERCISE),
        ("foods", "nutrition_foods"): await unused_seed_key(api, UNFEATURED_FOOD),
        ("programs", "workout_plans"): await unused_seed_key(api, UNFEATURED_PROGRAM),
    }

    deleted = {
        key: await api.client.delete(f"{ADMIN}/{path}/{key}", headers=editor)
        for (path, _), key in targets.items()
    }
    async with api.app.state.engine.begin() as conn:
        await load_catalogue(conn, seed_data)

    assert {key: r.status_code for key, r in deleted.items()} == {key: 204 for key in targets.values()}
    async with api.db() as db:
        for (path, table), key in targets.items():
            archived = await db.scalar(text(f"SELECT archived_at FROM {table} WHERE key = :k"), {"k": key})  # noqa: S608
            assert archived is not None, key
            assert (await api.client.get(f"{ADMIN}/{path}/{key}", headers=editor)).status_code == 404
            assert (await api.client.get(f"/api/v1/{path}/{key}")).status_code == 404


async def test_a_deleted_exercises_slug_is_never_given_out_again(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    await api.client.post(f"{ADMIN}/exercises", headers=editor, json=exercise_body())
    await api.client.delete(f"{ADMIN}/exercises/cable_fly_low", headers=editor)

    again = await api.client.post(f"{ADMIN}/exercises", headers=editor, json=exercise_body(name="Low Fly"))

    assert again.json()["error"]["fields"]["slug"]["key"] == "errors.already_used"


async def test_routine_ids_belong_to_one_program(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    first = await api.client.post(f"{ADMIN}/programs", headers=editor, json=program_body())
    second = await api.client.post(f"{ADMIN}/programs", headers=editor, json=program_body(name="Other"))
    seeded = (await api.client.get(f"{ADMIN}/programs/full_body_3day", headers=editor)).json()["routines"][0]
    routine = program_body()["routines"][0] | {"id": seeded["id"]}
    schedule = [{"day": "mon", "routine_id": seeded["id"]}, {"day": "thu", "routine_id": seeded["id"]}]
    taken_by_seed = await api.client.put(
        f"{ADMIN}/programs/two_day_starter",
        headers=editor,
        json=program_body(routines=[routine], schedule=schedule),
    )
    resaved = await api.client.put(f"{ADMIN}/programs/two_day_starter", headers=editor, json=program_body())

    assert first.status_code == 201
    assert second.status_code == 422
    assert second.json()["error"]["fields"] == {
        "routines[0].id": {"key": "errors.already_used", "params": {}}
    }
    assert set(taken_by_seed.json()["error"]["fields"]) == {"routines[0].id"}
    assert resaved.status_code == 200, resaved.text


def new_routine(name: str = "Day B") -> dict[str, Any]:
    routine: dict[str, Any] = program_body()["routines"][0]
    return routine | {"id": None, "name": name}


async def test_a_new_routine_gets_the_next_free_id(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    body = program_body(
        routines=[new_routine("Day A"), new_routine("Day B")],
        schedule=[{"day": "mon", "routine_index": 0}, {"day": "thu", "routine_index": 1}],
    )

    made = await api.client.post(f"{ADMIN}/programs", headers=editor, json=body)

    assert made.status_code == 201, made.text
    program = made.json()
    assert [(r["id"], r["name"]) for r in program["routines"]] == [
        ("two_day_starter_r1", "Day A"),
        ("two_day_starter_r2", "Day B"),
    ]
    assert [(d["day"], d["routine_id"]) for d in program["schedule"] if d["routine_id"]] == [
        ("mon", "two_day_starter_r1"),
        ("thu", "two_day_starter_r2"),
    ]


async def test_a_removed_routine_keeps_its_id_reserved(edited_catalog: Api) -> None:
    """Logged workouts keep `routine_ref`: a removed routine's id must never name another routine."""
    api = edited_catalog
    editor = await staff(api, "content_editor")
    old_id = "two_day_starter_r1"
    assert (
        await api.client.post(f"{ADMIN}/programs", headers=editor, json=program_body())
    ).status_code == 201
    by_index = [{"day": "mon", "routine_index": 0}, {"day": "thu", "routine_index": 0}]

    replaced = await api.client.put(
        f"{ADMIN}/programs/two_day_starter",
        headers=editor,
        json=program_body(routines=[new_routine()], schedule=by_index),
    )
    back_here = await api.client.put(f"{ADMIN}/programs/two_day_starter", headers=editor, json=program_body())
    elsewhere = await api.client.post(f"{ADMIN}/programs", headers=editor, json=program_body(name="Other"))

    assert replaced.status_code == 200, replaced.text
    assert [r["id"] for r in replaced.json()["routines"]] == ["two_day_starter_r2"]
    for refused in (back_here, elsewhere):
        assert refused.status_code == 422
        assert refused.json()["error"]["fields"] == {
            "routines[0].id": {"key": "errors.already_used", "params": {}}
        }
    async with api.db() as db:
        row = (
            await db.execute(
                text("SELECT archived_at IS NOT NULL, position FROM workout_plan_routines WHERE key = :k"),
                {"k": old_id},
            )
        ).one()
    assert tuple(row) == (True, None)


@pytest.mark.parametrize(
    "day",
    [
        {"day": "mon", "routine_index": 1},
        {"day": "mon", "routine_index": 0, "routine_id": "two_day_starter_r1"},
        {"day": "mon", "routine_id": "nowhere"},
    ],
)
async def test_a_schedule_day_names_one_routine_of_the_program(catalog_api: Api, day: dict[str, Any]) -> None:
    editor = await staff(catalog_api, "content_editor")
    schedule = [day, {"day": "thu", "routine_id": "two_day_starter_r1"}]

    response = await catalog_api.client.post(
        f"{ADMIN}/programs", headers=editor, json=program_body(schedule=schedule)
    )

    assert response.status_code == 422
    assert set(response.json()["error"]["fields"]) == {"schedule"}


@pytest.mark.parametrize(
    ("path", "body", "field"),
    [
        ("programs", program_body(name="P" * 81), "name"),
        (
            "programs",
            program_body(routines=[program_body()["routines"][0] | {"name": "R" * 81}]),
            "routines[0].name",
        ),
        (
            "programs",
            program_body(routines=[program_body()["routines"][0] | {"focus": "F" * 61}]),
            "routines[0].focus",
        ),
        ("muscle-groups", {"name": "G" * 41, "order": 9}, "name"),
        ("foods", food_body(display_name="F" * 81), "display_name"),
        ("foods", food_body(portions=[{"label": "L" * 81, "grams": 100}]), "portions[0].label"),
    ],
)
async def test_text_longer_than_its_column_is_a_field_error(
    catalog_api: Api, path: str, body: dict[str, Any], field: str
) -> None:
    editor = await staff(catalog_api, "content_editor")

    response = await catalog_api.client.post(f"{ADMIN}/{path}", headers=editor, json=body)

    assert response.status_code == 422, response.text
    assert response.json()["error"]["fields"][field]["key"] == "errors.too_long"


async def test_a_long_group_rename_is_a_field_error(edited_catalog: Api) -> None:
    editor = await staff(edited_catalog, "content_editor")

    response = await edited_catalog.client.patch(
        f"{ADMIN}/muscle-groups/chest", headers=editor, json={"name": "G" * 61}
    )

    assert set(response.json()["error"]["fields"]) == {"name"}


@pytest.mark.parametrize(
    ("path", "body", "field"),
    [
        ("exercises", exercise_body(recommended_sets="3\x00"), "recommended_sets"),
        ("exercises", exercise_body(recommended_reps="8\x00"), "recommended_reps"),
        ("exercises", exercise_body(recommended_rest="60\x00"), "recommended_rest"),
        ("exercises", exercise_body(name="Fly\x00"), "name"),
        (
            "programs",
            program_body(
                routines=[
                    program_body()["routines"][0]
                    | {
                        "exercises": [
                            {"exercise_id": "flat_bench_press", "sets": 3, "reps": "8\x00", "rest_s": 90}
                        ]
                    }
                ]
            ),
            "routines[0].exercises[0].reps",
        ),
        ("foods", food_body(source="label\x00"), "source"),
    ],
)
async def test_a_nul_character_is_a_field_error(
    catalog_api: Api, path: str, body: dict[str, Any], field: str
) -> None:
    editor = await staff(catalog_api, "content_editor")

    response = await catalog_api.client.post(f"{ADMIN}/{path}", headers=editor, json=body)

    assert response.status_code == 422, response.text
    assert field in response.json()["error"]["fields"]


async def test_saving_a_program_keeps_its_target_weights(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    async with api.db() as db:
        key = await db.scalar(
            text("SELECT key FROM workout_plans WHERE kind = 'program' ORDER BY key LIMIT 1")
        )
        await db.execute(
            text(
                "UPDATE workout_plan_exercises SET target_kg = 42.5 WHERE routine_id IN (SELECT r.id FROM"
                " workout_plan_routines r JOIN workout_plans p ON p.id = r.plan_id WHERE p.key = :k)"
            ),
            {"k": key},
        )
        await db.commit()
    seed_only = text(
        "SELECT r.key, e.position, e.target_kg FROM workout_plans p"
        " JOIN workout_plan_routines r ON r.plan_id = p.id"
        " JOIN workout_plan_exercises e ON e.routine_id = r.id WHERE p.key = :k ORDER BY r.key, e.position"
    )
    async with api.db() as db:
        before = (await db.execute(seed_only, {"k": key})).all()
    held = (await api.client.get(f"{ADMIN}/programs/{key}", headers=editor)).json()

    saved = await api.client.put(
        f"{ADMIN}/programs/{key}",
        headers=editor,
        json={k: v for k, v in held.items() if k not in ("id", "status")},
    )

    assert saved.status_code == 200, saved.text
    # The server works out each routine's `estimated_minutes` (API.md §19), so a seed value may change.
    assert without_minutes(saved.json()) == without_minutes(held)
    async with api.db() as db:
        assert (await db.execute(seed_only, {"k": key})).all() == before


def without_minutes(program: dict[str, Any]) -> dict[str, Any]:
    return program | {"routines": [routine | {"estimated_minutes": None} for routine in program["routines"]]}


async def test_a_published_program_takes_only_published_exercises(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    await api.client.post(f"{ADMIN}/exercises", headers=editor, json=exercise_body())
    held = (await api.client.get(f"{ADMIN}/programs/full_body_3day", headers=editor)).json()
    body = {k: v for k, v in held.items() if k not in ("id", "status")}
    body["routines"][0]["exercises"][0]["exercise_id"] = "cable_fly_low"

    response = await api.client.put(f"{ADMIN}/programs/full_body_3day", headers=editor, json=body)

    assert reason(response) == "draft_exercise"
    public = (await api.client.get("/api/v1/programs/full_body_3day")).json()
    assert "cable_fly_low" not in {e["exercise_id"] for r in public["routines"] for e in r["exercises"]}


async def test_a_new_food_records_who_made_it(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")

    await api.client.post(f"{ADMIN}/foods", headers=editor, json=food_body())

    async with api.db() as db:
        row = (
            await db.execute(
                text("SELECT updated_by, admin_edited_at FROM nutrition_foods WHERE key = 'sprouts_chaat'")
            )
        ).one()
    assert row.updated_by is not None
    assert row.admin_edited_at is not None


async def test_two_admins_scheduling_the_same_dates_get_one_409(edited_catalog: Api) -> None:
    """The other admin's write holds the slot's lock while it inserts; this one waits, then sees the clash."""
    api = edited_catalog
    editor = await staff(api, "content_editor")
    start = TODAY + timedelta(days=200)
    async with api.app.state.engine.connect() as other:
        transaction = await other.begin()
        await other.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('admin:featured:explore_exercise', 0))")
        )
        await other.execute(
            text(
                "INSERT INTO featured_items (slot, item_key, start_on, end_on)"
                " VALUES ('explore_exercise', 'deadlift', :start, :end)"
            ),
            {"start": start, "end": start + timedelta(days=3)},
        )
        body = featured_body(start=str(start), end=str(start + timedelta(days=5)))
        waiting = asyncio.create_task(api.client.post(f"{ADMIN}/featured", headers=editor, json=body))
        await asyncio.sleep(0.3)
        await transaction.commit()
        response = await waiting

    assert reason(response) == "overlap"
    assert response.json()["error"]["details"]["clash"]


async def test_two_exercises_with_one_slug_at_once_give_one_422(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")

    responses = await asyncio.gather(
        api.client.post(f"{ADMIN}/exercises", headers=editor, json=exercise_body(name="One")),
        api.client.post(f"{ADMIN}/exercises", headers=editor, json=exercise_body(name="Two")),
    )

    assert sorted(r.status_code for r in responses) == [201, 422]
