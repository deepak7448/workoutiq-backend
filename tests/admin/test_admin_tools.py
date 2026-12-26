"""The admin's list tools (API.md §19, 2026-12-25): stat-tile summaries, the exercise `type` filter, page
jumps, bulk actions, top-bar search and notifications, and exercises as CSV (export, then import with a
preview)."""

import csv
import io
import threading
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, text, update

from app.core.errors import AppError
from app.models.auth import AuditLog
from app.models.catalogue import Exercise, ExerciseMedia, MediaUpload
from app.services.admin import exercise_csv
from tests.admin.helpers import app_user, staff
from tests.admin.test_catalogue import exercise_body, featured_body
from tests.admin.test_media import catalog_version
from tests.admin.test_people import send_report
from tests.conftest import Api
from tests.helpers import bearer

pytestmark = pytest.mark.integration

ADMIN = "/api/v1/admin"


async def get(api: Api, path: str, headers: dict[str, str], **params: Any) -> Any:
    response = await api.client.get(f"{ADMIN}{path}", headers=headers, params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def total(api: Api, path: str, headers: dict[str, str], **params: Any) -> int:
    count: int = (await get(api, path, headers, limit=1, **params))["total"]
    return count


# --- summaries ---


async def test_catalogue_summaries_match_the_lists(catalog_api: Api) -> None:
    api = catalog_api
    admin = await staff(api)

    exercises = await get(api, "/exercises/summary", admin)
    programs = await get(api, "/programs/summary", admin)
    foods = await get(api, "/foods/summary", admin)

    assert exercises["total"] == await total(api, "/exercises", admin)
    assert exercises["published"] == await total(api, "/exercises", admin, status="published")
    assert exercises["draft"] == await total(api, "/exercises", admin, status="draft")
    # No media is uploaded in the seed: every exercise is pending.
    assert exercises["media_pending"] == exercises["total"]
    assert programs["total"] == await total(api, "/programs", admin)
    assert programs["premium"] == await total(api, "/programs", admin, access="premium")
    assert programs["published"] + programs["draft"] == programs["total"]
    assert foods["total"] == await total(api, "/foods", admin)
    for diet in ("veg", "vegan", "egg", "non_veg"):
        assert foods[diet] == await total(api, "/foods", admin, diet=diet)


async def test_an_exercise_with_a_file_is_not_media_pending(edited_catalog: Api) -> None:
    api = edited_catalog
    admin = await staff(api)
    before = (await get(api, "/exercises/summary", admin))["media_pending"]
    async with api.db() as db:
        exercise_id = await db.scalar(select(Exercise.id).where(Exercise.key == "flat_bench_press"))
        video = ExerciseMedia.exercise_id == exercise_id, ExerciseMedia.kind == "video"
        await db.execute(update(ExerciseMedia).where(*video).values(status="ready"))
        await db.commit()

    assert (await get(api, "/exercises/summary", admin))["media_pending"] == before - 1


async def test_people_summaries(api: Api) -> None:
    admin = await staff(api)
    support = await staff(api, "support")
    user_id, body = await app_user(api)
    await app_user(api, "ravi@example.com")
    report_id = await send_report(api, bearer(body["tokens"]))
    await send_report(api, bearer(body["tokens"]), key="k2")
    await api.client.patch(
        f"{ADMIN}/reports/{report_id}/status", headers=support, json={"status": "in_review"}
    )
    await api.client.patch(f"{ADMIN}/users/{user_id}/status", headers=admin, json={"status": "suspended"})

    users = await get(api, "/users/summary", admin)
    reports_for_support = await get(api, "/reports/summary", support)
    reports_for_admin = await get(api, "/reports/summary", admin)

    assert users["total"] == await total(api, "/users", admin)
    assert users["suspended"] == 1 == await total(api, "/users", admin, status="suspended")
    assert users["active_7d"] == await total(api, "/users", admin, last_active="7d")
    assert users["premium"] == 0
    assert reports_for_support == {"open": 1, "assigned_to_me": 1, "resolved_7d": 0}
    assert reports_for_admin["assigned_to_me"] == 0


async def test_summaries_follow_the_lists_permissions(catalog_api: Api) -> None:
    api = catalog_api
    editor = await staff(api, "content_editor")

    for path in ("/users/summary", "/reports/summary"):
        assert (await api.client.get(f"{ADMIN}{path}", headers=editor)).status_code == 403
    assert (await api.client.get(f"{ADMIN}/exercises/summary", headers=editor)).status_code == 200


async def test_summary_is_never_given_out_as_a_key(edited_catalog: Api) -> None:
    api = edited_catalog
    admin = await staff(api)

    created = await api.client.post(
        f"{ADMIN}/exercises", headers=admin, json=exercise_body(name="Summary", slug="summary")
    )

    assert created.status_code == 201, created.text
    assert created.json()["id"] == "summary_2"


# --- the type filter and page jumps ---


async def test_exercises_filter_by_type(catalog_api: Api) -> None:
    api = catalog_api
    admin = await staff(api)

    page = await get(api, "/exercises", admin, type="cardio", limit=500)

    assert page["items"]
    assert {item["exercise_type"] for item in page["items"]} == {"cardio"}
    assert page["total"] < await total(api, "/exercises", admin)
    bad = await api.client.get(f"{ADMIN}/exercises", headers=admin, params={"type": "yoga"})
    assert list(bad.json()["error"]["fields"]) == ["type"]


async def test_a_catalogue_list_jumps_to_a_page(catalog_api: Api) -> None:
    api = catalog_api
    admin = await staff(api)
    everything = (await get(api, "/exercises", admin, limit=500))["items"]

    third = await get(api, "/exercises", admin, limit=15, page=3)
    after_third = await get(api, "/exercises", admin, limit=15, cursor=third["next_cursor"])
    past_the_end = await get(api, "/exercises", admin, limit=15, page=1000)

    assert [item["id"] for item in third["items"]] == [item["id"] for item in everything[30:45]]
    assert [item["id"] for item in after_third["items"]] == [item["id"] for item in everything[45:60]]
    assert third["total"] == len(everything)
    assert past_the_end == {"items": [], "next_cursor": None, "total": len(everything)}


async def test_a_page_and_a_cursor_together_are_refused(catalog_api: Api) -> None:
    api = catalog_api
    admin = await staff(api)
    first = await get(api, "/foods", admin, limit=5)

    both = await api.client.get(
        f"{ADMIN}/foods", headers=admin, params={"page": 2, "cursor": first["next_cursor"]}
    )
    zero = await api.client.get(f"{ADMIN}/foods", headers=admin, params={"page": 0})
    keyset = await api.client.get(f"{ADMIN}/users", headers=admin, params={"page": 2})

    assert list(both.json()["error"]["fields"]) == ["page"]
    assert list(zero.json()["error"]["fields"]) == ["page"]
    assert keyset.status_code == 200  # keyset lists have no `page`: an unknown parameter is ignored


# --- bulk actions ---


async def bulk(api: Api, headers: dict[str, str], action: str, ids: list[str]) -> Any:
    return await api.client.post(
        f"{ADMIN}/exercises/bulk", headers=headers, json={"action": action, "ids": ids}
    )


async def test_bulk_publish_keeps_the_single_actions_rules(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    admin = await staff(api)
    await api.client.post(f"{ADMIN}/exercises", headers=editor, json=exercise_body())  # no primary muscle
    mapped = exercise_body(name="Cable Fly High", slug="cable-fly-high")
    await api.client.post(f"{ADMIN}/exercises", headers=editor, json=mapped)
    mapping = {"primary": ["pectoralis_major_sternal"], "secondary": []}
    saved = await api.client.put(f"{ADMIN}/mapping/cable_fly_high", headers=editor, json=mapping)
    assert saved.status_code == 200, saved.text

    response = await bulk(api, editor, "publish", ["cable_fly_low", "cable_fly_high", "no_such"])

    assert response.status_code == 200, response.text
    results = {item["id"]: item for item in response.json()["results"]}
    assert list(results) == ["cable_fly_low", "cable_fly_high", "no_such"]
    assert results["cable_fly_high"] == {"id": "cable_fly_high", "result": "done", "error": None}
    blocked = results["cable_fly_low"]["error"]
    assert (blocked["code"], blocked["details"]["reason"]) == ("conflict", "no_primary_muscle")
    assert results["no_such"]["error"]["code"] == "not_found"
    statuses = {e["id"]: e["status"] for e in (await get(api, "/exercises", admin, q="cable fly "))["items"]}
    assert statuses == {"cable_fly_low": "draft", "cable_fly_high": "published"}
    audit = (await get(api, "/audit", admin))["items"][0]
    assert (audit["action"], audit["target"]["id"]) == ("exercise.publish", "cable_fly_high")
    async with api.db() as db:
        details = await db.scalar(
            select(AuditLog.details).where(
                AuditLog.action == "exercise.publish", AuditLog.target_id == "cable_fly_high"
            )
        )
    assert details == {"via": "bulk"}


async def test_bulk_delete_and_unpublish_are_blocked_like_the_single_ones(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    await api.client.post(f"{ADMIN}/featured", headers=editor, json=featured_body())  # flat_bench_press
    await api.client.post(f"{ADMIN}/exercises", headers=editor, json=exercise_body())

    deleted = (await bulk(api, editor, "delete", ["flat_bench_press", "cable_fly_low"])).json()["results"]
    unpublished = (await bulk(api, editor, "unpublish", ["flat_bench_press"])).json()["results"]

    assert deleted[0]["error"]["details"]["reason"] == "featured"
    assert deleted[1]["result"] == "done"
    assert unpublished[0]["error"]["details"]["reason"] == "featured"
    assert (await api.client.get(f"{ADMIN}/exercises/cable_fly_low", headers=editor)).status_code == 404


async def test_bulk_makes_one_catalogue_version_and_none_when_nothing_changed(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    for n in range(3):
        body = exercise_body(name=f"Cable Fly {n}", slug=f"cable-fly-{n}")
        assert (await api.client.post(f"{ADMIN}/exercises", headers=editor, json=body)).status_code == 201
    before = await catalog_version(api)

    done = (await bulk(api, editor, "delete", ["cable_fly_0", "cable_fly_1", "cable_fly_2"])).json()
    blocked = (await bulk(api, editor, "delete", ["cable_fly_0"])).json()

    assert [item["result"] for item in done["results"]] == ["done"] * 3
    assert blocked["results"][0]["result"] == "blocked"
    assert await catalog_version(api) == before + 1


async def test_bulk_needs_the_actions_permissions_and_a_short_list(catalog_api: Api) -> None:
    api = catalog_api
    support = await staff(api, "support")
    admin = await staff(api)

    assert (await bulk(api, support, "publish", ["flat_bench_press"])).status_code == 403
    assert (await bulk(api, support, "delete", ["flat_bench_press"])).status_code == 403
    twice = await bulk(api, admin, "publish", ["flat_bench_press", "flat_bench_press"])
    too_many = await bulk(api, admin, "publish", [f"e{n}" for n in range(101)])
    no_csrf = await api.client.post(
        f"{ADMIN}/exercises/bulk",
        headers={"Cookie": admin["Cookie"]},
        json={"action": "publish", "ids": ["a"]},
    )
    assert list(twice.json()["error"]["fields"]) == ["ids"]
    assert list(too_many.json()["error"]["fields"]) == ["ids"]
    assert no_csrf.json()["error"]["code"] == "csrf_failed"


# --- search ---


async def test_search_shows_only_the_types_a_role_may_list(catalog_api: Api) -> None:
    api = catalog_api
    editor = await staff(api, "content_editor")
    support = await staff(api, "support")
    await app_user(api, "benchley@example.com")

    for_editor = await get(api, "/search", editor, q="bench")
    by_email = await get(api, "/search", support, q="BENCHLEY@example.com")

    assert {hit["type"] for hit in for_editor} <= {"exercise", "program", "food", "muscle"}
    exercises = [hit for hit in for_editor if hit["type"] == "exercise"]
    assert 0 < len(exercises) <= 5
    assert all("bench" in hit["title"].lower() for hit in exercises)
    assert [(hit["type"], hit["subtitle"]) for hit in by_email if hit["type"] == "user"] == [
        ("user", "benchley@example.com")
    ]


async def test_searching_people_opens_nobodys_page(api: Api) -> None:
    support = await staff(api, "support")
    await app_user(api, "asha@example.com")
    async with api.db() as db:
        views_before = await db.scalar(select(func.count()).where(AuditLog.action == "user.view"))

    await get(api, "/search", support, q="asha@example.com")

    async with api.db() as db:
        assert await db.scalar(select(func.count()).where(AuditLog.action == "user.view")) == views_before


@pytest.mark.parametrize("q", ["a", "x" * 81, "a\x00b"])
async def test_search_text_is_bounded(api: Api, q: str) -> None:
    admin = await staff(api)

    response = await api.client.get(f"{ADMIN}/search", headers=admin, params={"q": q})

    assert list(response.json()["error"]["fields"]) == ["q"]


# --- notifications ---


async def add_video_upload(api: Api, user_id: uuid.UUID, status: str, reason: str | None = None) -> None:
    async with api.db() as db:
        db.add(
            MediaUpload(
                user_id=user_id,
                purpose="exercise_video",
                target_ref={"exercise": "flat_bench_press", "kind": "video"},
                declared_type="video/mp4",
                declared_size=1000,
                staging_key="staging/x",
                status=status,
                reason=reason,
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )
        await db.commit()


async def me(api: Api, headers: dict[str, str]) -> uuid.UUID:
    return uuid.UUID((await api.client.get("/api/v1/me", headers=headers)).json()["id"])


async def test_notifications_show_reports_and_your_videos_until_seen(catalog_api: Api) -> None:
    api = catalog_api
    support = await staff(api, "support")
    editor = await staff(api, "content_editor")
    _, body = await app_user(api)
    await send_report(api, bearer(body["tokens"]))
    await add_video_upload(api, await me(api, editor), "rejected", "video_too_long")
    await add_video_upload(api, await me(api, support), "ready")  # not the editor's
    await add_video_upload(api, await me(api, editor), "pending")  # not checked yet

    for_support = await get(api, "/notifications", support)
    for_editor = await get(api, "/notifications", editor)
    async with api.db() as db:
        audit_before = await db.scalar(select(func.count()).select_from(AuditLog))
    seen = await api.client.post(f"{ADMIN}/notifications/seen", headers=editor)
    after = await get(api, "/notifications", editor)
    async with api.db() as db:
        assert await db.scalar(select(func.count()).select_from(AuditLog)) == audit_before

    assert [item["kind"] for item in for_support["items"]] == ["video_ready", "report_new"]
    assert for_support["items"][1]["detail"] == "bug"
    assert for_support["unread"] == 2
    [video] = for_editor["items"]  # content editors don't see reports
    assert (video["kind"], video["target_id"], video["name"], video["detail"], video["unread"]) == (
        "video_rejected",
        "flat_bench_press",
        "Flat bench press",
        "video_too_long",
        True,
    )
    assert seen.status_code == 204
    assert after["unread"] == 0
    assert after["items"][0]["unread"] is False
    assert after["total"] == 1


async def test_notifications_page_by_keyset(api: Api) -> None:
    admin = await staff(api)
    _, body = await app_user(api)
    for n in range(5):
        await send_report(api, bearer(body["tokens"]), key=f"k{n}")

    first = await get(api, "/notifications", admin, limit=2)
    rest: list[Any] = []
    cursor = first["next_cursor"]
    while cursor:
        page = await get(api, "/notifications", admin, limit=2, cursor=cursor)
        rest += page["items"]
        cursor = page["next_cursor"]

    ids = [item["id"] for item in first["items"] + rest]
    assert len(ids) == len(set(ids)) == first["total"] == 5


# --- CSV export and import ---


def rows_of(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))


async def export(api: Api, headers: dict[str, str], **params: Any) -> str:
    response = await api.client.get(f"{ADMIN}/exercises/export.csv", headers=headers, params=params)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "text/csv; charset=utf-8"
    assert response.headers["content-disposition"] == 'attachment; filename="exercises.csv"'
    return response.text


async def preview(api: Api, headers: dict[str, str], data: bytes) -> Any:
    return await api.client.post(f"{ADMIN}/exercises/import", headers=headers, content=data)


def as_csv(rows: list[dict[str, str]]) -> bytes:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue().encode()


async def test_export_has_the_lists_rows_and_columns(catalog_api: Api) -> None:
    api = catalog_api
    support = await staff(api, "support")

    rows = rows_of(await export(api, support, type="cardio", sort="name", order="desc"))
    listed = (await get(api, "/exercises", support, type="cardio", sort="name", order="desc", limit=500))[
        "items"
    ]

    assert [row["id"] for row in rows] == [item["id"] for item in listed]
    assert list(rows[0]) == [*exercise_csv.COLUMNS, *exercise_csv.READ_ONLY]
    first = listed[0]
    assert rows[0]["movement_steps"].split("\n") == first["movement_steps"]
    assert rows[0]["primary_muscles"]
    assert rows[0]["image"] == "pending"


async def test_export_refuses_more_rows_than_it_may_hold(
    catalog_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = catalog_api
    admin = await staff(api)
    monkeypatch.setattr(exercise_csv, "MAX_ROWS", 3)

    response = await api.client.get(f"{ADMIN}/exercises/export.csv", headers=admin)

    assert response.json()["error"]["fields"] == {"rows": {"key": "errors.too_large", "params": {"max": 3}}}


def test_cells_a_spreadsheet_would_run_are_escaped_and_read_back() -> None:
    formulas = (
        "=1+1",
        "+1",
        "-1",
        "@SUM(A1)",
        "\tx",
        "\rx",
        " =1+1",
        "\n =1",
        "\uff1dcmd",
        "\uff0d1",
        "\uff0b1",
        "\uff20x",
    )
    for cell in formulas:
        assert exercise_csv.safe_cell(cell) == "'" + cell
        assert exercise_csv.plain_cell(exercise_csv.safe_cell(cell)) == cell
    for cell in ("Bench", " Bench", "a\n=b"):
        assert exercise_csv.safe_cell(cell) == cell
    assert exercise_csv.plain_cell("'quoted") == "'quoted"


def test_reading_stops_one_row_past_the_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """The broken quote after the cap is never read: the file isn't parsed whole before the count."""
    monkeypatch.setattr(exercise_csv, "MAX_ROWS", 2)
    header = ",".join(exercise_csv.COLUMNS).encode()

    with pytest.raises(AppError) as refused:
        exercise_csv.import_lines(header + b"\n" + b"x\n" * 3 + b'"never closed\n')

    assert refused.value.fields == {"rows": {"key": "errors.too_large", "params": {"max": 2}}}


def test_a_wide_header_is_refused_after_one_column_more_than_every_column() -> None:
    header = ",".join(f"c{n}" for n in range(20_000)).encode()

    with pytest.raises(AppError) as refused:
        exercise_csv.import_lines(header + b"\nx\n")

    assert max(int(name[8:-1]) for name in refused.value.fields if name.startswith("columns[")) == len(
        exercise_csv.ALL_COLUMNS
    )


async def test_the_file_is_read_in_the_check_thread(
    catalog_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    threads = []
    read = exercise_csv.import_lines

    def recorded(data: bytes) -> Any:
        threads.append(threading.current_thread().name)
        return read(data)

    monkeypatch.setattr(exercise_csv, "import_lines", recorded)
    admin = await staff(catalog_api)

    await preview(catalog_api, admin, (await export(catalog_api, admin, q="flat bench press")).encode())

    assert threads[0].startswith("file-check")


async def test_an_export_imports_back_unchanged(catalog_api: Api) -> None:
    api = catalog_api
    admin = await staff(api)
    data = (await export(api, admin)).encode()

    response = await preview(api, admin, data)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["counts"]["unchanged"] == len(rows_of(data.decode())) > 200
    assert body["counts"]["create"] == body["counts"]["update"] == body["counts"]["error"] == 0
    apply = await api.client.post(f"{ADMIN}/exercises/import/{body['token']}/apply", headers=admin)
    assert apply.json() == {"create": 0, "update": 0, "unchanged": body["counts"]["unchanged"], "error": 0}


async def test_import_previews_then_applies(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    [row] = rows_of(await export(api, editor, q="flat bench press"))[:1]
    # A formula is only text here (refused by the rest rule); a written one's leading ' is taken off again.
    formula = dict(row, recommended_rest="=90 s")
    new = dict(row, id="", name="Floor Press Wide", slug="floor-press-wide", description="'=a formula")

    with_error = (await preview(api, editor, as_csv([formula]))).json()
    ok = (await preview(api, editor, as_csv([dict(row, recommended_rest="120 s"), new]))).json()

    assert with_error["token"] is None
    assert with_error["rows"][0]["action"] == "error"
    assert list(with_error["rows"][0]["fields"]) == ["recommended_rest"]
    assert [(r["row"], r["action"], r["id"]) for r in ok["rows"]] == [
        (2, "update", "flat_bench_press"),
        (3, "create", None),
    ]
    async with api.db() as db:  # nothing saved by the preview, not even an audit row
        assert await db.scalar(select(func.count()).where(Exercise.slug == "floor-press-wide")) == 0
        assert await db.scalar(select(func.count()).where(AuditLog.details["via"].astext == "import")) == 0
    apply_path = f"{ADMIN}/exercises/import/{ok['token']}/apply"
    applied = await api.client.post(apply_path, headers=editor)
    assert applied.json() == {"create": 1, "update": 1, "unchanged": 0, "error": 0}
    created = await get(api, "/exercises/floor_press_wide", editor)
    assert (created["status"], created["description"]) == ("draft", "=a formula")
    assert (await get(api, "/exercises/flat_bench_press", editor))["recommended_rest"] == "120 s"
    assert (await api.client.post(apply_path, headers=editor)).status_code == 404  # a token is used once
    async with api.db() as db:
        imported = select(AuditLog.action).where(AuditLog.details["via"].astext == "import")
        assert sorted(await db.scalars(imported)) == ["exercise.create", "exercise.edit"]


async def test_an_import_is_outdated_when_an_exercise_changed_since_its_preview(edited_catalog: Api) -> None:
    api = edited_catalog
    editor = await staff(api, "content_editor")
    rows = rows_of(await export(api, editor, q="flat bench press"))[:1]
    token = (await preview(api, editor, as_csv([dict(rows[0], recommended_rest="120 s")]))).json()["token"]
    body = await get(api, "/exercises/flat_bench_press", editor)
    edit = {k: v for k, v in body.items() if k in exercise_body()} | {"recommended_rest": "75 s"}
    assert (
        await api.client.put(f"{ADMIN}/exercises/flat_bench_press", headers=editor, json=edit)
    ).status_code == 200

    response = await api.client.post(f"{ADMIN}/exercises/import/{token}/apply", headers=editor)

    assert response.status_code == 409
    assert response.json()["error"]["details"]["reason"] == "import_outdated"
    assert (await get(api, "/exercises/flat_bench_press", editor))["recommended_rest"] == "75 s"


async def test_rows_are_checked_against_each_other(catalog_api: Api) -> None:
    api = catalog_api
    admin = await staff(api)
    [row] = rows_of(await export(api, admin, q="flat bench press"))[:1]
    new = dict(row, id="", name="Twin Press", slug="twin-press")

    body = (await preview(api, admin, as_csv([new, dict(new, slug="twin-press-2"), row, row]))).json()

    assert [r["action"] for r in body["rows"]] == ["create", "error", "unchanged", "error"]
    assert body["rows"][1]["fields"] == {"name": {"key": "errors.already_used", "params": {}}}
    assert body["rows"][3]["fields"] == {"id": {"key": "errors.field_invalid", "params": {}}}


async def test_a_preview_row_shows_at_most_120_characters_of_a_cell(catalog_api: Api) -> None:
    api = catalog_api
    admin = await staff(api)
    [row] = rows_of(await export(api, admin, q="flat bench press"))[:1]

    body = (await preview(api, admin, as_csv([dict(row, id="x" * 5000, name="N" * 5000)]))).json()

    assert (len(body["rows"][0]["id"]), len(body["rows"][0]["name"])) == (120, 120)


@asynccontextmanager
async def exercises_locked(api: Api) -> AsyncIterator[None]:
    """Someone else holding the exercises lock (a single create or update being saved)."""
    async with api.app.state.engine.connect() as other:
        await other.execute(text("SELECT pg_advisory_lock(hashtextextended('admin:exercises', 0))"))
        try:
            yield
        finally:
            await other.execute(text("SELECT pg_advisory_unlock(hashtextextended('admin:exercises', 0))"))


async def test_a_preview_doesnt_wait_for_the_exercises_lock_and_apply_waits_only_so_long(
    catalog_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = catalog_api
    admin = await staff(api)
    [row] = rows_of(await export(api, admin, q="flat bench press"))[:1]
    monkeypatch.setattr(exercise_csv, "LOCK_TIMEOUT", timedelta(milliseconds=200))

    async with exercises_locked(api):
        previewed = await preview(api, admin, as_csv([dict(row, recommended_rest="120 s")]))
        token = previewed.json()["token"]
        applied = await api.client.post(f"{ADMIN}/exercises/import/{token}/apply", headers=admin)

    assert previewed.status_code == 200, previewed.text
    assert applied.status_code == 409
    assert applied.json()["error"]["details"]["reason"] == "import_outdated"
    assert (await get(api, "/exercises/flat_bench_press", admin))["recommended_rest"] != "120 s"


async def test_an_import_token_is_its_makers_only(catalog_api: Api) -> None:
    api = catalog_api
    admin = await staff(api)
    editor = await staff(api, "content_editor")
    token = (await preview(api, admin, (await export(api, admin, q="flat bench press")).encode())).json()[
        "token"
    ]

    other = await api.client.post(f"{ADMIN}/exercises/import/{token}/apply", headers=editor)
    unknown = await api.client.post(f"{ADMIN}/exercises/import/{'a' * 32}/apply", headers=admin)

    assert other.status_code == unknown.status_code == 404


async def test_import_needs_create_and_edit(catalog_api: Api) -> None:
    api = catalog_api
    support = await staff(api, "support")

    assert (await preview(api, support, b"id,name\n")).status_code == 403


async def template(api: Api, headers: dict[str, str]) -> Any:
    return await api.client.get(f"{ADMIN}/exercises/import/template.csv", headers=headers)


async def test_the_template_is_the_export_header_and_one_new_row_that_imports(catalog_api: Api) -> None:
    api = catalog_api
    editor = await staff(api, "content_editor")

    response = await template(api, editor)

    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "text/csv; charset=utf-8"
    assert response.headers["content-disposition"] == 'attachment; filename="exercises-template.csv"'
    assert response.headers["cache-control"] == "no-store"
    exported = await export(api, editor, q="flat bench press")
    assert response.text.split("\r\n")[0] == exported.split("\r\n")[0]
    [row] = rows_of(response.text)
    assert row["id"] == ""
    assert row["name"] == "Kettlebell floor press"
    assert all(row[name] == "" for name in exercise_csv.READ_ONLY)
    previewed = (await preview(api, editor, response.content)).json()
    assert previewed["counts"] == {"create": 1, "update": 0, "unchanged": 0, "error": 0}
    assert previewed["token"] is not None


async def test_the_template_needs_exercises_create(catalog_api: Api) -> None:
    api = catalog_api

    assert (await template(api, await staff(api, "support"))).status_code == 403
    assert (await template(api, await staff(api))).status_code == 200


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (b"PK\x03\x04" + b"\x00" * 40, "file_type_not_allowed"),  # a spreadsheet (zip), not CSV
        (b"%PDF-1.4\n1 0 obj", "file_type_not_allowed"),
        (b"id,name\n\xff\xfe,x\n", "file_type_not_allowed"),  # not UTF-8
        (b"id,name\nx\x00,y\n", "file_type_not_allowed"),  # a NUL byte
        (b"id,name\nx,<script>alert(1)</script>\n", "file_has_hidden_content"),
        (b'id,name\n"x,y\n', "file_unreadable"),  # a quote never closed
    ],
)
async def test_only_plain_csv_text_is_taken(catalog_api: Api, data: bytes, code: str) -> None:
    api = catalog_api
    admin = await staff(api)

    response = await preview(api, admin, data)

    assert (response.status_code, response.json()["error"]["code"]) == (422, code)


async def test_the_header_and_row_count_are_checked(
    catalog_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = catalog_api
    admin = await staff(api)
    data = (await export(api, admin, type="cardio")).encode()
    header, _, rest = data.partition(b"\r\n")

    missing = await preview(api, admin, header.replace(b"slug,", b"") + b"\r\n" + rest)
    unknown = await preview(api, admin, header + b",extra\r\n")
    empty = await preview(api, admin, header + b"\r\n")
    monkeypatch.setattr(exercise_csv, "MAX_ROWS", 2)
    too_many = await preview(api, admin, data)

    assert missing.json()["error"]["fields"] == {
        "columns.slug": {"key": "errors.field_required", "params": {}}
    }
    assert list(unknown.json()["error"]["fields"]) == [f"columns[{len(header.split(b','))}]"]
    assert list(empty.json()["error"]["fields"]) == ["rows"]
    assert too_many.json()["error"]["fields"]["rows"] == {"key": "errors.too_large", "params": {"max": 2}}


async def test_a_large_file_is_refused(catalog_api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    api = catalog_api
    admin = await staff(api)
    monkeypatch.setattr(exercise_csv, "MAX_FILE_BYTES", 100)

    response = await preview(api, admin, b"id,name\n" + b"x,y\n" * 50)

    assert response.json()["error"]["code"] == "file_too_large"


async def test_bulk_delete_and_import_check_their_second_permission(catalog_api: Api) -> None:
    """No role in the matrix has publish without delete, or create without edit: take them away here."""
    api = catalog_api
    editor = await staff(api, "content_editor")
    exercises = api.app.state.rbac["content_editor"]["exercises"]
    api.app.state.rbac["content_editor"]["exercises"] = exercises - {"delete", "edit"}

    delete = await bulk(api, editor, "delete", ["flat_bench_press"])
    publish = await bulk(api, editor, "publish", ["flat_bench_press"])
    imported = await preview(api, editor, b"id,name\n")
    apply = await api.client.post(f"{ADMIN}/exercises/import/{'a' * 32}/apply", headers=editor)

    assert delete.status_code == imported.status_code == apply.status_code == 403
    assert publish.status_code == 200
