"""The admin Dashboard (API.md §19): real counts over a chosen range of India days, growth against the range
start, what needs attention, content totals, and the recent audit entries for `audit.view` only."""

import uuid
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from app.models.admin import UserReport
from app.models.auth import User
from app.models.catalogue import Exercise, ExerciseMedia, MuscleGroup
from app.models.nutrition import NutritionFood
from app.models.programs import WorkoutPlan
from app.models.workouts import UserWorkout
from tests.admin.helpers import app_user, staff
from tests.admin.test_catalogue import exercise_body
from tests.admin.test_people import USERS, send_report
from tests.conftest import Api
from tests.helpers import bearer, error_code

pytestmark = pytest.mark.integration

DASHBOARD = "/api/v1/admin/dashboard"
INDIA = ZoneInfo("Asia/Kolkata")


def days_ago(days: int) -> datetime:
    return datetime.now(UTC) - timedelta(days=days)


async def dashboard(api: Api, headers: dict[str, str], **params: Any) -> dict[str, Any]:
    response = await api.client.get(DASHBOARD, headers=headers, params=params)
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()
    return data


async def test_the_dashboard_has_the_agreed_shape_and_shows_recent_audit(api: Api) -> None:
    admin = await staff(api)
    user_id, _ = await app_user(api)
    await api.client.patch(f"{USERS}/{user_id}/status", headers=admin, json={"status": "suspended"})
    await api.client.get(f"{USERS}/{user_id}", headers=admin)  # a view: logged, but not a change

    data = await dashboard(api, admin)

    today = datetime.now(INDIA).date()
    assert set(data) == {"sample", "range", "kpis", "attention", "series", "content", "system", "recent"}
    assert data["sample"] is False
    assert data["range"] == {"days": 14, "start": str(today - timedelta(days=13)), "end": str(today)}
    assert [kpi["id"] for kpi in data["kpis"]] == ["users", "exercises", "programs"]
    # One app user, verified now (staff left out): none at the range start, so no growth figure.
    assert data["kpis"][0] == {"id": "users", "value": 1, "change_pct": None}
    assert set(data["attention"]) == {"missing_media", "drafts", "open_reports"}
    assert set(data["content"]) == {"exercises", "programs", "muscle_groups", "foods", "media_files"}
    assert data["system"] == {"database": "ok"}
    for series in data["series"]:
        assert len(series["points"]) == 14
        assert series["points"][-1]["date"] == str(today)
        assert (series["total"], series["change_pct"]) == (0, None)  # nothing saved, before or now
    assert data["recent"][0]["action"] == "user.suspend"
    assert data["recent"][0]["target_name"] is None  # never a person's name
    assert data["recent"][0]["who_name"] == "Riya"


async def test_the_range_is_one_of_the_offered_lengths(api: Api) -> None:
    admin = await staff(api)

    week = await dashboard(api, admin, days=7)
    other = await api.client.get(DASHBOARD, headers=admin, params={"days": 10})
    word = await api.client.get(DASHBOARD, headers=admin, params={"days": "week"})

    today = datetime.now(INDIA).date()
    assert week["range"] == {"days": 7, "start": str(today - timedelta(days=6)), "end": str(today)}
    assert [len(series["points"]) for series in week["series"]] == [7, 7]
    for refused in (other, word):
        assert refused.status_code == 422
        assert error_code(refused) == "validation_failed"
        assert set(refused.json()["error"]["fields"]) == {"days"}


async def test_growth_counts_what_was_live_at_the_range_start(edited_catalog: Api) -> None:
    api = edited_catalog
    admin = await staff(api)
    old, _ = await app_user(api, "old@example.com")
    gone, _ = await app_user(api, "gone@example.com")
    await app_user(api, "new1@example.com")
    await app_user(api, "new2@example.com")
    async with api.db() as db:
        await db.execute(update(User).where(User.id.in_([old, gone])).values(email_verified_at=days_ago(20)))
        await db.execute(update(User).where(User.id == gone).values(status="deleted", deleted_at=days_ago(1)))
        await db.execute(update(Exercise).values(created_at=days_ago(60)))
        keys = list(await db.scalars(select(Exercise.key).order_by(Exercise.key).limit(3)))
        await db.execute(update(Exercise).where(Exercise.key == keys[0]).values(archived_at=days_ago(30)))
        await db.execute(update(Exercise).where(Exercise.key.in_(keys[1:])).values(archived_at=days_ago(2)))
        await db.commit()
        all_exercises = await db.scalar(select(func.count()).select_from(Exercise))
    created = await api.client.post("/api/v1/admin/exercises", headers=admin, json=exercise_body())
    assert created.status_code == 201, created.text

    kpis = {kpi["id"]: kpi for kpi in (await dashboard(api, admin))["kpis"]}

    # Users: old and gone at the start (2); old, new1 and new2 now (3).
    assert kpis["users"] == {"id": "users", "value": 3, "change_pct": 50.0}
    # Exercises: all but the one archived before the range at the start; two archived and one added since.
    assert all_exercises is not None
    before, now = all_exercises - 1, all_exercises - 3 + 1
    assert kpis["exercises"]["value"] == now
    assert kpis["exercises"]["change_pct"] == round((now - before) / before * 100, 1)
    # The seed load put every program in today: none at the range start.
    assert kpis["programs"]["change_pct"] is None


async def test_attention_and_content_count_live_rows(edited_catalog: Api) -> None:
    api = edited_catalog
    admin = await staff(api)
    _, body = await app_user(api)
    before = await dashboard(api, admin)

    created = await api.client.post("/api/v1/admin/exercises", headers=admin, json=exercise_body())
    assert created.status_code == 201, created.text
    reports = [await send_report(api, bearer(body["tokens"]), key=f"k{n}") for n in range(3)]
    async with api.db() as db:
        await db.execute(update(UserReport).where(UserReport.id == reports[1]).values(status="in_review"))
        await db.execute(
            update(UserReport)
            .where(UserReport.id == reports[2])
            .values(status="resolved", resolved_at=datetime.now(UTC))
        )
        # A media file on one exercise that had none.
        bare = await db.scalar(
            select(Exercise.id)
            .where(Exercise.archived_at.is_(None), Exercise.key != created.json()["id"])
            .where(~Exercise.media.any(ExerciseMedia.status == "ready"))
            .limit(1)
        )
        await db.execute(
            insert(ExerciseMedia)
            .values(exercise_id=bare, kind="image", status="ready")
            .on_conflict_do_update(index_elements=["exercise_id", "kind"], set_={"status": "ready"})
        )
        await db.commit()
        live_groups = await db.scalar(select(func.count()).where(MuscleGroup.archived_at.is_(None)))
        live_foods = await db.scalar(select(func.count()).where(NutritionFood.archived_at.is_(None)))
        live_programs = await db.scalar(
            select(func.count()).where(WorkoutPlan.kind == "program", WorkoutPlan.archived_at.is_(None))
        )

    after = await dashboard(api, admin)

    # The new draft has no media (+1), the exercise that got a file leaves the list (-1).
    assert after["attention"] == {
        "missing_media": before["attention"]["missing_media"],
        "drafts": before["attention"]["drafts"] + 1,
        "open_reports": before["attention"]["open_reports"] + 2,  # open and in review, not resolved
    }
    assert after["content"] == {
        "exercises": before["content"]["exercises"] + 1,
        "programs": live_programs,
        "muscle_groups": live_groups,
        "foods": live_foods,
        "media_files": before["content"]["media_files"] + 1,
    }
    assert after["kpis"][1]["value"] == after["content"]["exercises"]


async def test_series_totals_compare_with_the_range_before(api: Api) -> None:
    admin = await staff(api)
    first, _ = await app_user(api, "first@example.com")
    second, _ = await app_user(api, "second@example.com")
    today = datetime.now(INDIA).date()

    def noon(days_back: int) -> datetime:
        return datetime.combine(today - timedelta(days=days_back), time(12), INDIA).astimezone(UTC)

    starts = [
        (first, noon(0)),
        (first, noon(0)),
        (second, noon(3)),
        (first, noon(10)),  # the 7 days before
        (second, noon(20)),  # older still: in neither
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

    series = {s["id"]: s for s in (await dashboard(api, admin, days=7))["series"]}

    assert (series["workouts_per_day"]["total"], series["workouts_per_day"]["change_pct"]) == (3, 200.0)
    assert (series["daily_active_users"]["total"], series["daily_active_users"]["change_pct"]) == (2, 100.0)
    assert series["workouts_per_day"]["points"][-1] == {"date": str(today), "value": 2}
    assert series["daily_active_users"]["points"][-1] == {"date": str(today), "value": 1}
