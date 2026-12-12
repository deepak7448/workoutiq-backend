"""What the admin's writes leave behind (API.md §19, DATA_MODEL §14, §17): the seed keeps admin edits, a
deleted item still in someone's history stays readable, the dashboard counts India days, and every write route
adds exactly one audit row, which nobody can change."""

import uuid
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.core.config import Settings
from app.models.auth import AuditLog
from app.models.workouts import UserWorkout
from app.seed.load import load_catalogue
from app.seed.read import SeedData, read_seed
from tests.admin.helpers import app_user, staff
from tests.admin.test_catalogue import (
    ADMIN,
    UNUSED_EXERCISE,
    exercise_body,
    featured_body,
    food_body,
    program_body,
    unused_seed_key,
)
from tests.conftest import Api
from tests.helpers import bearer, put_sets, put_workout, workout_body
from tests.integration.test_route_permissions import api_routes
from tests.integration.test_seed import data_copy, edit_json, load

pytestmark = pytest.mark.integration

INDIA = ZoneInfo("Asia/Kolkata")


async def reload_seed(api: Api, seed_data: SeedData) -> None:
    async with api.app.state.engine.begin() as conn:
        await load_catalogue(conn, seed_data)


async def test_the_seed_keeps_admin_edits_even_after_the_editor_is_purged(
    edited_catalog: Api, seed_data: SeedData
) -> None:
    """The five tables protected since 0013, through `admin_edited_at`: purging the staff account blanks
    `updated_by` (ON DELETE SET NULL) and must not reopen the rows to the seed."""
    api = edited_catalog
    editor = await staff(api, "content_editor")
    editor_id = (await api.client.get("/api/v1/me", headers=editor)).json()["id"]
    muscle = (await api.client.get(f"{ADMIN}/muscles/teres_major", headers=editor)).json()
    muscle_body = {k: muscle[k] or "" for k in ("display_name", "common_name", "group", "primary_function")}
    program = (await api.client.get(f"{ADMIN}/programs/full_body_3day", headers=editor)).json()
    food = (await api.client.get(f"{ADMIN}/foods/roti", headers=editor)).json()
    portions = [{k: v for k, v in p.items() if v is not None} for p in food["portions"]]
    food_input = {k: food[k] for k in ("display_name", "category", "state", "diet_tags")} | food["per_100g"]

    edits = [
        await api.client.patch(
            f"{ADMIN}/muscle-groups/chest", headers=editor, json={"name": "Chest (edited)"}
        ),
        await api.client.put(
            f"{ADMIN}/muscles/teres_major",
            headers=editor,
            json=muscle_body | {"location": "Edited", "related": muscle["related"]},
        ),
        await api.client.put(
            f"{ADMIN}/programs/full_body_3day",
            headers=editor,
            json={k: v for k, v in program.items() if k not in ("id", "status")} | {"description": "Edited"},
        ),
        await api.client.put(
            f"{ADMIN}/foods/roti",
            headers=editor,
            json=food_input
            | {"hindi_name": food["hindi_name"] or "", "portions": portions, "source": "Edited"},
        ),
    ]
    async with api.db() as db:
        await db.execute(
            text(
                "UPDATE anatomy_models SET display_name = 'Edited', admin_edited_at = now()"
                " WHERE key = (SELECT key FROM anatomy_models ORDER BY key LIMIT 1)"
            )
        )
        await db.execute(text("DELETE FROM users WHERE id = :id"), {"id": editor_id})
        await db.commit()

    await reload_seed(api, seed_data)

    assert [r.status_code for r in edits] == [200, 200, 200, 200], [r.text for r in edits]
    async with api.db() as db:
        kept = (
            await db.execute(
                text(
                    "SELECT (SELECT display_name FROM muscle_groups WHERE key = 'chest'),"
                    " (SELECT location FROM anatomical_muscles WHERE key = 'teres_major'),"
                    " (SELECT description FROM workout_plans WHERE key = 'full_body_3day'),"
                    " (SELECT source FROM nutrition_foods WHERE key = 'roti'),"
                    " (SELECT display_name FROM anatomy_models ORDER BY key LIMIT 1),"
                    " (SELECT count(*) FROM nutrition_foods WHERE key = 'roti' AND updated_by IS NULL)"
                )
            )
        ).one()
    assert tuple(kept) == ("Chest (edited)", "Edited", "Edited", "Edited", "Edited", 1)


ROUTINE_ROW = text(
    "SELECT p.key, r.archived_at IS NOT NULL, r.name FROM workout_plan_routines r"
    " JOIN workout_plans p ON p.id = r.plan_id WHERE r.key = :k"
)


async def test_the_seed_archives_a_dropped_routine_and_never_revives_it(
    edited_catalog: Api, seed_data: SeedData, settings: Settings, tmp_path: Path
) -> None:
    api = edited_catalog
    copy = data_copy(settings, tmp_path)

    def drop_fb_c(content: dict[str, Any]) -> None:
        program = next(p for p in content["programs"] if p["id"] == "full_body_3day")
        program["routines"] = [r for r in program["routines"] if r["id"] != "fb_c"]
        if "schedule" in program:  # not in the Hindi overlay
            program["schedule"] = [
                d | {"routine_id": None} if d["routine_id"] == "fb_c" else d for d in program["schedule"]
            ]
            program["days_per_week"] = 2

    edit_json(copy / "programs.json", drop_fb_c)
    edit_json(copy / "i18n" / "hi_IN" / "programs.json", drop_fb_c)

    dropped = await load(api, read_seed(copy))
    restored = await load(api, seed_data)

    assert dropped.tables["workout_plan_routines"].removed == 1
    assert "workout_plan_routines/fb_c" in restored.kept_admin_edits
    async with api.db() as db:
        assert tuple((await db.execute(ROUTINE_ROW, {"k": "fb_c"})).one()) == (
            "full_body_3day",
            True,
            "Full body C",
        )
    program = (await api.client.get("/api/v1/programs/full_body_3day")).json()
    assert [r["id"] for r in program["routines"]] == ["fb_a", "fb_b"]


async def test_the_seed_never_moves_a_routine_another_program_owns(
    edited_catalog: Api, seed_data: SeedData
) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    assert (
        await api.client.post(f"{ADMIN}/programs", headers=editor, json=program_body())
    ).status_code == 201
    async with api.db() as db:
        # The admin's routine now holds a key the seed files also use.
        await db.execute(text("UPDATE workout_plan_routines SET key = 'old_fb_a' WHERE key = 'fb_a'"))
        await db.execute(
            text("UPDATE workout_plan_routines SET key = 'fb_a' WHERE key = 'two_day_starter_r1'")
        )
        await db.commit()

    report = await load(api, seed_data)

    assert "workout_plan_routines/fb_a" in report.kept_admin_edits
    async with api.db() as db:
        assert tuple((await db.execute(ROUTINE_ROW, {"k": "fb_a"})).one()) == (
            "two_day_starter",
            False,
            "Day A",
        )
    admin_view = (await api.client.get(f"{ADMIN}/programs/two_day_starter", headers=editor)).json()
    assert [e["exercise_id"] for e in admin_view["routines"][0]["exercises"]] == ["flat_bench_press"]


async def test_a_deleted_exercise_stays_in_the_history_that_uses_it(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    key = await unused_seed_key(api, UNUSED_EXERCISE)
    _, body = await app_user(api)
    phone = bearer(body["tokens"])
    workout = workout_body()
    workout["exercises"] = [workout["exercises"][0] | {"exercise_id": key}]
    assert (await put_workout(api.client, phone, workout)).status_code in (200, 201)
    assert (await put_sets(api.client, phone, workout)).status_code in (200, 201)

    deleted = await api.client.delete(f"{ADMIN}/exercises/{key}", headers=editor)

    assert deleted.status_code == 204
    history = await api.client.get(f"/api/v1/workouts/{workout['client_uuid']}", headers=phone)
    assert history.status_code == 200
    assert [x["exercise_id"] for x in history.json()["exercises"]] == [key]
    assert (await api.client.get(f"/api/v1/exercises/{key}")).status_code == 404


@pytest.mark.parametrize("delete", [False, True])
async def test_an_old_workout_still_syncs_after_its_exercise_is_unpublished(
    edited_catalog: Api, delete: bool
) -> None:
    """User decision 2026-12-11 (D-14): a workout may use an exercise this person logged before, whatever
    staff did to it since."""
    api = edited_catalog
    editor = await staff(api, "content_editor")
    key = await unused_seed_key(api, UNUSED_EXERCISE)
    _, body = await app_user(api)
    phone = bearer(body["tokens"])
    workout = workout_body()
    workout["exercises"] = [workout["exercises"][0] | {"exercise_id": key}]
    assert (await put_workout(api.client, phone, workout)).status_code == 201

    unpublished = await api.client.post(f"{ADMIN}/exercises/{key}/unpublish", headers=editor)
    if delete:
        assert (await api.client.delete(f"{ADMIN}/exercises/{key}", headers=editor)).status_code == 204
    workout["notes"] = "Edited after the exercise was unpublished."
    resynced = await put_workout(api.client, phone, workout)
    sets = await put_sets(api.client, phone, workout)

    assert unpublished.status_code == 200, unpublished.text
    assert resynced.status_code == 200, resynced.text
    assert sets.status_code == 200, sets.text


async def test_a_draft_this_person_never_logged_is_refused_in_a_workout(edited_catalog: Api) -> None:
    """Someone else's log doesn't count (owner-only), and a never-published draft is refused."""
    api = edited_catalog
    editor = await staff(api, "content_editor")
    created = await api.client.post(f"{ADMIN}/exercises", headers=editor, json=exercise_body())
    unpublished_key = await unused_seed_key(api, UNUSED_EXERCISE)
    _, logger = await app_user(api, "logger@example.com")
    logged = workout_body()
    logged["exercises"] = [logged["exercises"][0] | {"exercise_id": unpublished_key}]
    assert (await put_workout(api.client, bearer(logger["tokens"]), logged)).status_code == 201
    await api.client.post(f"{ADMIN}/exercises/{unpublished_key}/unpublish", headers=editor)
    _, body = await app_user(api, "other@example.com")
    responses = []
    for key in ("cable_fly_low", unpublished_key):
        workout = workout_body()
        workout["exercises"] = [workout["exercises"][0] | {"exercise_id": key}]
        responses.append(await put_workout(api.client, bearer(body["tokens"]), workout))

    assert created.status_code == 201
    for response in responses:
        assert response.status_code == 422
        assert set(response.json()["error"]["fields"]) == {"exercises[0].exercise_id"}


async def test_the_dashboard_counts_workouts_by_india_day(api: Api) -> None:
    admin = await staff(api)
    first, _ = await app_user(api, "first@example.com")
    second, _ = await app_user(api, "second@example.com")
    today = datetime.now(INDIA).date()
    yesterday = today - timedelta(days=1)

    def at(day: Any, hour: int, minute: int = 0) -> datetime:
        return datetime.combine(day, time(hour, minute), INDIA).astimezone(UTC)

    starts = [
        (first, at(today, 0, 30)),  # 19:00 UTC the day before: still today in India
        (second, at(today, 10)),
        (second, at(yesterday, 23, 30)),  # 18:00 UTC: yesterday in India
    ]
    async with api.db() as db:
        db.add_all(
            UserWorkout(
                user_id=user_id,
                client_uuid=uuid.uuid4(),
                name="Upper A",
                started_at=started,
                tz_offset_min=330,
                duration_s=1800,
            )
            for user_id, started in starts
        )
        await db.commit()

    data = (await api.client.get(f"{ADMIN}/dashboard", headers=admin)).json()

    series = {s["id"]: {p["date"]: p["value"] for p in s["points"]} for s in data["series"]}
    assert series["workouts_per_day"][str(today)] == 2
    assert series["workouts_per_day"][str(yesterday)] == 1
    assert series["daily_active_users"][str(today)] == 2
    assert series["daily_active_users"][str(yesterday)] == 1
    week_start = today - timedelta(days=today.weekday())
    kpis = {kpi["id"]: kpi["value"] for kpi in data["kpis"]}
    assert kpis["workouts_this_week"] == 2 + (yesterday >= week_start)


async def test_audit_rows_cant_be_changed_or_deleted(api: Api) -> None:
    await staff(api)

    for statement in ("UPDATE audit_logs SET action = 'x'", "DELETE FROM audit_logs"):
        async with api.db() as db:
            with pytest.raises(DBAPIError, match="append-only"):
                await db.execute(text(statement))


async def audit_rows(api: Api) -> int:
    async with api.db() as db:
        return (await db.execute(select(func.count()).select_from(AuditLog))).scalar_one()


# Written by parts 3-4 (uploads, 3D versions), each checked by its own tests (tests/admin/test_media.py,
# test_anatomy.py); a kept upload's audit row is written by the worker, not the route.
ASSET_ROUTES = {
    ("POST", "/api/v1/admin/media/{exercise_id}/{kind}/uploads"),
    ("POST", "/api/v1/admin/media/uploads/{upload_id}/complete"),
    ("DELETE", "/api/v1/admin/media/{exercise_id}/{kind}"),
    ("POST", "/api/v1/admin/anatomy/{body}/uploads"),
    ("POST", "/api/v1/admin/anatomy/uploads/{upload_id}/complete"),
    ("PUT", "/api/v1/admin/anatomy/{body}/versions/{version}/mesh-mapping"),
    ("POST", "/api/v1/admin/anatomy/{body}/versions/{version}/accept-loss"),
    ("POST", "/api/v1/admin/anatomy/{body}/versions/{version}/publish"),
    ("POST", "/api/v1/admin/anatomy/{body}/rollback"),
    ("DELETE", "/api/v1/admin/anatomy/{body}/versions/{version}"),
    ("POST", "/api/v1/admin/anatomy/{body}/versions/{version}/diff"),  # a read with a body: no row
}


async def test_every_write_route_adds_exactly_one_audit_row(edited_catalog: Api) -> None:
    api = edited_catalog
    admin = await staff(api)
    user_id, body = await app_user(api)
    report = await api.client.post(
        "/api/v1/reports",
        json={"type": "bug", "description": "Froze.", "platform": "android", "app_version": "1.4.0"},
        headers=bearer(body["tokens"]) | {"Idempotency-Key": "k1"},
    )
    muscle = (await api.client.get(f"{ADMIN}/muscles/teres_major", headers=admin)).json()
    muscle_input = {k: muscle[k] or "" for k in ("display_name", "common_name", "group", "location")}
    muscle_input |= {"primary_function": muscle["primary_function"], "related": muscle["related"]}
    featured: dict[str, Any] = {}  # the entry the featured steps work on, once created

    steps: list[tuple[str, str, str, Any]] = [
        ("PATCH", "/config/{key}", "/config/coach_enabled", {"value": False}),
        ("PATCH", "/users/{user_id}/status", f"/users/{user_id}/status", {"status": "suspended"}),
        (
            "PATCH",
            "/reports/{report_id}/status",
            f"/reports/{report.json()['id']}/status",
            {"status": "in_review"},
        ),
        ("PUT", "/reports/{report_id}/note", f"/reports/{report.json()['id']}/note", {"note": "Looking."}),
        ("POST", "/exercises", "/exercises", exercise_body()),
        ("PUT", "/exercises/{exercise_id}", "/exercises/cable_fly_low", exercise_body(description="Edited.")),
        (
            "PUT",
            "/mapping/{exercise_id}",
            "/mapping/cable_fly_low",
            {"primary": ["pectoralis_major_sternal"], "secondary": []},
        ),
        ("POST", "/exercises/{exercise_id}/publish", "/exercises/cable_fly_low/publish", None),
        ("POST", "/exercises/{exercise_id}/unpublish", "/exercises/cable_fly_low/unpublish", None),
        ("DELETE", "/exercises/{exercise_id}", "/exercises/cable_fly_low", None),
        ("PUT", "/muscles/{muscle_id}", "/muscles/teres_major", muscle_input),
        ("POST", "/muscle-groups", "/muscle-groups", {"name": "Grip", "order": 20}),
        ("PATCH", "/muscle-groups/{group_id}", "/muscle-groups/grip", {"name": "Grip work"}),
        ("DELETE", "/muscle-groups/{group_id}", "/muscle-groups/grip", None),
        ("POST", "/programs", "/programs", program_body()),
        ("PUT", "/programs/{program_id}", "/programs/two_day_starter", program_body(description="Edited.")),
        ("POST", "/programs/{program_id}/publish", "/programs/two_day_starter/publish", None),
        ("POST", "/programs/{program_id}/unpublish", "/programs/two_day_starter/unpublish", None),
        ("DELETE", "/programs/{program_id}", "/programs/two_day_starter", None),
        ("POST", "/foods", "/foods", food_body()),
        ("PUT", "/foods/{food_id}", "/foods/sprouts_chaat", food_body(kcal=130)),
        ("DELETE", "/foods/{food_id}", "/foods/sprouts_chaat", None),
        ("POST", "/featured", "/featured", featured_body()),
        ("PUT", "/featured/{item_id}", "/featured/{id}", featured_body(item_id="deadlift")),
        ("DELETE", "/featured/{item_id}", "/featured/{id}", None),
        ("POST", "/featured/{item_id}/restore", "/featured/{id}/restore", featured),
        ("DELETE", "/users/{user_id}", f"/users/{user_id}", {"typed_email": "asha@example.com"}),
    ]

    counted = set()
    for method, template, url, sent in steps:
        url = url.replace("{id}", str(featured.get("id")))
        before = await audit_rows(api)
        response = await api.client.request(method, f"{ADMIN}{url}", headers=admin, json=sent)
        assert response.status_code < 300, (method, url, response.text)
        assert await audit_rows(api) - before == 1, (method, url)
        if template == "/featured" and method == "POST":
            featured |= response.json()
        counted.add((method, f"{ADMIN}{template}"))

    writes = {
        (method, route.path)
        for route in api_routes(api.app.routes)
        if isinstance(route, APIRoute) and route.path.startswith(ADMIN)
        for method in route.methods or ()
        if method != "GET"
    }
    assert writes - ASSET_ROUTES == counted
