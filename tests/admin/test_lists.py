"""Admin lists filter, sort and page on the server (API.md §19 "Lists", user 2026-12-25): every sortable
column in both directions, read a page at a time, comes back in order, whole and once."""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, get_args

import pytest
from sqlalchemy import select, update

from app.models.auth import Profile, User
from app.models.billing import Subscription, SubscriptionProduct
from app.models.workouts import UserWorkout
from app.schemas.admin import AuditList, ReportList, SubscriberList, UserList
from app.schemas.admin_assets import MediaList
from app.schemas.admin_content import ExerciseList, FoodList, ProgramList
from tests.admin.helpers import app_user, staff
from tests.admin.test_people import send_report
from tests.conftest import Api
from tests.helpers import bearer

pytestmark = pytest.mark.integration

ADMIN = "/api/v1/admin"
Item = dict[str, Any]


def sorts_of(params: type[Any]) -> tuple[str, ...]:
    return get_args(params.model_fields["sort"].annotation)


def text(value: str | None) -> str:
    """Close to how the database's en_US collation compares text: letters and digits, any case."""
    return "".join(char for char in (value or "").casefold() if char.isalnum())


async def read_all(
    api: Api, path: str, headers: dict[str, str], params: dict[str, Any], key: str | None = None
) -> tuple[list[Item], int]:
    """Every page in order by following `next_cursor`, and the total (the same on every page)."""
    items: list[Item] = []
    totals = set()
    cursor = None
    while True:
        response = await api.client.get(
            path, headers=headers, params=params | ({"cursor": cursor} if cursor else {})
        )
        assert response.status_code == 200, response.text
        page = response.json()[key] if key else response.json()
        items += page["items"]
        totals.add(page["total"])
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(totals) == 1
    return items, totals.pop()


async def check_every_sort(
    api: Api,
    path: str,
    headers: dict[str, str],
    shown: dict[str, Callable[[Item], Any]],
    row_id: Callable[[Item], Any],
    limit: int,
    key: str | None = None,
) -> None:
    """Each sort, both ways, page by page: in the order the column shows, every row once, the right total."""
    everyone, total = await read_all(api, path, headers, {"limit": 500}, key)
    assert len(everyone) == total > limit
    for sort, value in shown.items():
        for order in ("asc", "desc"):
            items, page_total = await read_all(
                api, path, headers, {"sort": sort, "order": order, "limit": limit}, key
            )
            values = [value(item) for item in items]
            assert values == sorted(values, reverse=order == "desc"), (sort, order)
            assert sorted(map(row_id, items)) == sorted(map(row_id, everyone)), (sort, order)
            assert page_total == total


def assert_cursor_refused(response: Any) -> None:
    assert response.status_code == 422, response.text
    assert list(response.json()["error"]["fields"]) == ["cursor"]


# --- users (keyset) ---


async def add_workouts(api: Api, user_id: uuid.UUID, count: int) -> None:
    async with api.db() as db:
        for n in range(count):
            db.add(
                UserWorkout(
                    user_id=user_id,
                    client_uuid=uuid.uuid4(),
                    name="Push",
                    started_at=datetime(2026, 12, 1, tzinfo=UTC) + timedelta(days=n),
                    tz_offset_min=330,
                    duration_s=3600,
                )
            )
        await db.commit()


async def add_subscription(api: Api, user_id: uuid.UUID, **values: Any) -> None:
    now = datetime.now(UTC)
    async with api.db() as db:
        product = await db.scalar(
            select(SubscriptionProduct.id).where(SubscriptionProduct.key == values.pop("product", "monthly"))
        )
        defaults = {
            "store": "google_play",
            "status": "active",
            "started_at": now,
            "current_period_end": now + timedelta(days=30),
            "auto_renews": True,
        }
        db.add(
            Subscription(
                user_id=user_id,
                product_id=product,
                original_transaction_ref=f"GPA.test-only-{uuid.uuid4()}",
                environment="production",
                last_verified_at=now,
                **(defaults | values),
            )
        )
        await db.commit()


async def people(api: Api) -> dict[str, str]:
    """The admin (Riya) and three app users with different names, plans, statuses, activity and workouts."""
    admin = await staff(api)
    asha, _ = await app_user(api, "asha@example.com")
    bina, _ = await app_user(api, "bina@example.com")
    chetan, _ = await app_user(api, "chetan@example.com")
    async with api.db() as db:
        await db.execute(update(Profile).where(Profile.user_id == bina).values(full_name="Bina"))
        await db.execute(update(Profile).where(Profile.user_id == chetan).values(full_name=None))
        await db.execute(update(User).where(User.id == chetan).values(status="suspended"))
        await db.execute(
            update(User).where(User.id == bina).values(last_active_at=datetime(2026, 12, 20, tzinfo=UTC))
        )
        await db.execute(
            update(User).where(User.id == asha).values(last_active_at=datetime(2026, 12, 22, tzinfo=UTC))
        )
        await db.commit()
    await add_workouts(api, bina, 2)
    await add_workouts(api, asha, 1)
    await add_subscription(api, chetan)
    return admin


async def test_users_sort_by_every_column(store_api: Api) -> None:
    admin = await people(store_api)
    shown: dict[str, Callable[[Item], Any]] = {
        "name": lambda u: text(u["display_name"]),
        "email": lambda u: text(u["email"]),
        "plan": lambda u: u["plan"],
        "status": lambda u: u["status"],
        "role": lambda u: u["role"],
        "joined": lambda u: u["joined"],
        "last_active": lambda u: u["last_active"] or "",
        "workouts": lambda u: u["workouts_logged"],
    }
    assert set(shown) == set(sorts_of(UserList))

    await check_every_sort(store_api, f"{ADMIN}/users", admin, shown, lambda u: u["id"], limit=2)


async def test_users_first_page_is_25_newest_first(api: Api) -> None:
    admin = await staff(api)
    async with api.db() as db:
        base = datetime(2026, 1, 1, tzinfo=UTC)
        db.add_all(
            User(email=f"p{n}@example.com", email_verified_at=base, created_at=base + timedelta(hours=n))
            for n in range(30)
        )
        await db.commit()

    page = (await api.client.get(f"{ADMIN}/users", headers=admin)).json()

    assert page["total"] == 31
    assert len(page["items"]) == 25
    assert page["items"][0]["email"] == "admin@example.com"  # joined last
    assert [u["email"] for u in page["items"][1:3]] == ["p29@example.com", "p28@example.com"]
    rest = (
        await api.client.get(f"{ADMIN}/users", headers=admin, params={"cursor": page["next_cursor"]})
    ).json()
    assert len(rest["items"]) == 6
    assert rest["next_cursor"] is None


async def test_users_sort_within_a_filter(store_api: Api) -> None:
    admin = await people(store_api)

    items, total = await read_all(
        store_api, f"{ADMIN}/users", admin, {"role": "user", "sort": "workouts", "order": "desc", "limit": 1}
    )

    assert total == 3
    assert [u["email"] for u in items] == ["bina@example.com", "asha@example.com", "chetan@example.com"]


async def test_users_filter_by_last_active(store_api: Api) -> None:
    admin = await people(store_api)  # the admin's own requests keep it active now
    await app_user(store_api, "dev@example.com")
    now = datetime.now(UTC)
    last_active = {
        "asha@example.com": now - timedelta(days=2),
        "bina@example.com": now - timedelta(days=20),
        "chetan@example.com": None,  # suspended, never used the app
        "dev@example.com": now - timedelta(days=40),
    }
    async with store_api.db() as db:
        for email, at in last_active.items():
            await db.execute(update(User).where(User.email == email).values(last_active_at=at))
        await db.commit()

    async def emails(**filters: str) -> list[str]:
        items, total = await read_all(store_api, f"{ADMIN}/users", admin, {"limit": 1, **filters})
        assert total == len(items)
        return sorted(u["email"] for u in items)

    assert await emails(last_active="7d") == ["admin@example.com", "asha@example.com"]
    assert await emails(last_active="30d") == ["admin@example.com", "asha@example.com", "bina@example.com"]
    assert await emails(last_active="over_30d") == ["chetan@example.com", "dev@example.com"]
    assert await emails(last_active="never") == ["chetan@example.com"]
    assert await emails(last_active="over_30d", status="active") == ["dev@example.com"]
    assert await emails(last_active="30d", role="user") == ["asha@example.com", "bina@example.com"]

    path = f"{ADMIN}/users"
    bad_value = await store_api.client.get(path, headers=admin, params={"last_active": "90d"})
    assert bad_value.status_code == 422
    assert list(bad_value.json()["error"]["fields"]) == ["last_active"]
    cursor = (
        await store_api.client.get(path, headers=admin, params={"last_active": "7d", "limit": 1})
    ).json()["next_cursor"]
    for other in ({"last_active": "30d"}, {}):
        assert_cursor_refused(
            await store_api.client.get(path, headers=admin, params={**other, "cursor": cursor})
        )


async def test_users_refuse_a_bad_sort_or_a_cursor_from_another_list(store_api: Api) -> None:
    admin = await people(store_api)
    path = f"{ADMIN}/users"

    bad_sort = await store_api.client.get(path, headers=admin, params={"sort": "password_hash"})
    bad_order = await store_api.client.get(path, headers=admin, params={"order": "up"})
    by_name = (await store_api.client.get(path, headers=admin, params={"sort": "name", "limit": 1})).json()
    cursor = by_name["next_cursor"]
    other_sort = await store_api.client.get(path, headers=admin, params={"sort": "email", "cursor": cursor})
    other_order = await store_api.client.get(
        path, headers=admin, params={"sort": "name", "order": "asc", "cursor": cursor}
    )
    other_filter = await store_api.client.get(
        path, headers=admin, params={"sort": "name", "plan": "free", "cursor": cursor}
    )

    assert bad_sort.status_code == bad_order.status_code == 422
    assert list(bad_sort.json()["error"]["fields"]) == ["sort"]
    assert list(bad_order.json()["error"]["fields"]) == ["order"]
    for response in (other_sort, other_order, other_filter):
        assert_cursor_refused(response)


# --- audit (keyset) ---


async def test_audit_sorts_by_when_who_and_role(api: Api) -> None:
    admin = await staff(api)
    support = await staff(api, "support")
    async with api.db() as db:
        support_id = await db.scalar(select(User.id).where(User.email == "support@example.com"))
        await db.execute(update(Profile).where(Profile.user_id == support_id).values(full_name="Arjun"))
        await db.commit()
    user_id, body = await app_user(api)
    report = await send_report(api, bearer(body["tokens"]))
    for status in ("suspended", "active"):
        await api.client.patch(f"{ADMIN}/users/{user_id}/status", headers=admin, json={"status": status})
    await api.client.put(f"{ADMIN}/reports/{report}/note", headers=support, json={"note": "Looking"})
    shown: dict[str, Callable[[Item], Any]] = {
        "when": lambda e: e["when"],
        "who": lambda e: text(e["who_name"]),
        "role": lambda e: e["role"],
    }
    assert set(shown) == set(sorts_of(AuditList))

    await check_every_sort(api, f"{ADMIN}/audit", admin, shown, lambda e: e["id"], limit=2)
    by_who = (
        await api.client.get(f"{ADMIN}/audit", headers=admin, params={"sort": "who", "limit": 1})
    ).json()
    reused = await api.client.get(f"{ADMIN}/audit", headers=admin, params={"cursor": by_who["next_cursor"]})
    assert_cursor_refused(reused)


# --- reports (keyset) ---


async def test_reports_filter_and_sort_by_every_column(catalog_api: Api) -> None:
    api = catalog_api
    admin = await staff(api)
    _, body = await app_user(api)
    asha = bearer(body["tokens"])
    await send_report(api, asha, "k1")
    bench = await send_report(
        api, asha, "k2", type="content_error", target_type="exercise", target_id="flat_bench_press"
    )
    await send_report(api, asha, "k3", type="content_error", target_type="food", target_id="paneer")
    done = await send_report(api, asha, "k4")
    await api.client.patch(f"{ADMIN}/reports/{bench}/status", headers=admin, json={"status": "in_review"})
    await api.client.patch(
        f"{ADMIN}/reports/{done}/status", headers=admin, json={"status": "resolved", "note": "Fixed"}
    )
    ranks = {"open": 0, "in_review": 1, "resolved": 2}
    shown: dict[str, Callable[[Item], Any]] = {
        "created": lambda r: r["created"],
        "type": lambda r: r["type"],
        "about": lambda r: text((r["about"] or {}).get("name")),
        "status": lambda r: ranks[r["status"]],
        "assigned": lambda r: text(r["assignee_name"]),
    }
    assert set(shown) == set(sorts_of(ReportList))

    await check_every_sort(api, f"{ADMIN}/reports", admin, shown, lambda r: r["id"], limit=1)
    bugs, total = await read_all(api, f"{ADMIN}/reports", admin, {"type": "bug", "limit": 1})
    in_review, _ = await read_all(api, f"{ADMIN}/reports", admin, {"status": "in_review"})
    assert total == 2
    assert {r["type"] for r in bugs} == {"bug"}
    assert [r["id"] for r in in_review] == [str(bench)]


# --- subscriptions (keyset, inside SubscriptionsData) ---


async def test_subscribers_sort_by_every_column(store_api: Api) -> None:
    api = store_api
    admin = await staff(api)
    now = datetime.now(UTC)
    rows: list[tuple[str, dict[str, Any]]] = [
        ("asha@example.com", {"store": "app_store", "product": "yearly"}),
        ("bina@example.com", {"status": "expired", "current_period_end": now - timedelta(days=3)}),
        ("chetan@example.com", {"auto_renews": False}),
    ]
    for n, (email, values) in enumerate(rows):
        user_id, _ = await app_user(api, email)
        await add_subscription(api, user_id, started_at=now - timedelta(days=n), **values)
    shown: dict[str, Callable[[Item], Any]] = {
        "user": lambda s: text(s["display_name"]),
        "product": lambda s: s["product_key"],
        "store": lambda s: s["store"],
        "started": lambda s: s["started_at"],
        "renews": lambda s: s["renews_on"] or s["access_until"] or "",
        "status": lambda s: s["status"],
    }
    assert set(shown) == set(sorts_of(SubscriberList))

    path = f"{ADMIN}/subscriptions"
    await check_every_sort(api, path, admin, shown, lambda s: s["started_at"], limit=1, key="subscribers")
    first = (await api.client.get(path, headers=admin, params={"limit": 1})).json()["subscribers"]
    reused = await api.client.get(
        path, headers=admin, params={"sort": "user", "cursor": first["next_cursor"]}
    )
    assert_cursor_refused(reused)


# --- the catalogue (offset) ---


async def test_exercises_filter_sort_and_page(catalog_api: Api) -> None:
    api = catalog_api
    admin = await staff(api)
    path = f"{ADMIN}/exercises"
    shown: dict[str, Callable[[Item], Any]] = {
        "name": lambda e: text(e["name"]),
        "category": lambda e: e["category"],
        "difficulty": lambda e: e["difficulty"],
        "status": lambda e: e["status"],
        "updated": lambda e: e["updated"] or "",
    }
    assert set(shown) == set(sorts_of(ExerciseList))

    await check_every_sort(api, path, admin, shown, lambda e: e["id"], limit=40)
    first = (await api.client.get(path, headers=admin)).json()
    assert len(first["items"]) == 25
    reused = await api.client.get(
        path, headers=admin, params={"sort": "category", "cursor": first["next_cursor"]}
    )
    assert_cursor_refused(reused)

    one = first["items"][0]
    for name, value, matches in [
        ("q", "PRESS", lambda e: "press" in e["name"].lower()),
        ("category", one["category"], lambda e: e["category"] == one["category"]),
        ("equipment", one["equipment_ids"][0], lambda e: one["equipment_ids"][0] in e["equipment_ids"]),
        ("difficulty", "advanced", lambda e: e["difficulty"] == "advanced"),
        ("status", "published", lambda e: e["status"] == "published"),
    ]:
        items, total = await read_all(api, path, admin, {name: value, "limit": 100})
        assert 0 < total == len(items), name
        assert all(map(matches, items)), name
    muscle = "pectoralis_major_sternal"
    chest = (await api.client.get(f"{ADMIN}/muscles/{muscle}/exercises", headers=admin)).json()
    items, _ = await read_all(api, path, admin, {"muscle": muscle, "limit": 100})
    assert sorted(e["id"] for e in items) == sorted(chest["exercise_ids"])


async def test_programs_filter_sort_and_page(catalog_api: Api) -> None:
    api = catalog_api
    admin = await staff(api)
    levels = {"beginner": 0, "intermediate": 1, "advanced": 2}
    shown: dict[str, Callable[[Item], Any]] = {
        "name": lambda p: text(p["name"]),
        "days": lambda p: p["days_per_week"],
        "level": lambda p: levels.get(p["level"], 3),
        "access": lambda p: p["access"],
        "routines": lambda p: len(p["routines"]),
        "status": lambda p: p["status"],
    }
    assert set(shown) == set(sorts_of(ProgramList))

    await check_every_sort(api, f"{ADMIN}/programs", admin, shown, lambda p: p["id"], limit=2)
    for name, value in [("level", "beginner"), ("access", "premium"), ("status", "published")]:
        items, total = await read_all(api, f"{ADMIN}/programs", admin, {name: value})
        assert 0 < total == len(items)
        assert {p[name] for p in items} == {value}
    named, _ = await read_all(api, f"{ADMIN}/programs", admin, {"q": "body"})
    assert named
    assert all("body" in p["name"].lower() for p in named)


async def test_foods_filter_sort_and_page(catalog_api: Api) -> None:
    api = catalog_api
    admin = await staff(api)
    shown: dict[str, Callable[[Item], Any]] = {
        "name": lambda f: text(f["display_name"]),
        "category": lambda f: f["category"],
        "kcal": lambda f: f["per_100g"]["kcal"],
        "protein": lambda f: f["per_100g"]["protein_g"],
        "carbs": lambda f: f["per_100g"]["carbs_g"],
        "fat": lambda f: f["per_100g"]["fat_g"],
    }
    assert set(shown) == set(sorts_of(FoodList))

    await check_every_sort(api, f"{ADMIN}/foods", admin, shown, lambda f: f["id"], limit=25)
    vegan, total = await read_all(api, f"{ADMIN}/foods", admin, {"diet": "vegan", "limit": 100})
    assert 0 < total == len(vegan)
    assert all("vegan" in f["diet_tags"] for f in vegan)
    dal, _ = await read_all(api, f"{ADMIN}/foods", admin, {"q": "dal", "category": vegan[0]["category"]})
    assert all("dal" in f["display_name"].lower() and f["category"] == vegan[0]["category"] for f in dal)


async def test_media_filter_sort_and_page(catalog_api: Api) -> None:
    api = catalog_api
    admin = await staff(api)
    shown: dict[str, Callable[[Item], Any]] = {
        "name": lambda m: text(m["name"]),
        "image": lambda m: m["media"]["image"]["status"],
        "video": lambda m: m["media"]["video"]["status"],
    }
    assert set(shown) == set(sorts_of(MediaList))

    await check_every_sort(api, f"{ADMIN}/media", admin, shown, lambda m: m["exercise_id"], limit=40)
    pending, total = await read_all(api, f"{ADMIN}/media", admin, {"status": "pending", "q": "squat"})
    assert 0 < total == len(pending)
    assert all("squat" in m["name"].lower() for m in pending)
    assert all("pending" in (m["media"]["image"]["status"], m["media"]["video"]["status"]) for m in pending)
    ready, ready_total = await read_all(api, f"{ADMIN}/media", admin, {"status": "ready"})
    assert ready_total == len(ready)


async def test_muscles_filter_and_page(catalog_api: Api) -> None:
    api = catalog_api
    admin = await staff(api)
    path = f"{ADMIN}/muscles"

    everything, total = await read_all(api, path, admin, {})
    chest, _ = await read_all(api, path, admin, {"group": "chest"})
    named, _ = await read_all(api, path, admin, {"q": "BICEPS"})
    first = (await api.client.get(path, headers=admin)).json()

    assert len(everything) == total > 25
    assert len(first["items"]) == 25
    assert chest
    assert {m["group"] for m in chest} == {"chest"}
    assert named
    assert all("biceps" in f"{m['display_name']} {m['common_name']}".lower() for m in named)
    sorted_ask = await api.client.get(path, headers=admin, params={"sort": "name"})
    assert sorted_ask.status_code == 200  # no sortable columns: an unknown parameter is ignored
    assert_cursor_refused(
        await api.client.get(path, headers=admin, params={"group": "chest", "cursor": first["next_cursor"]})
    )


async def test_featured_pages_25_at_a_time(catalog_api: Api) -> None:
    admin = await staff(catalog_api)

    page = (await catalog_api.client.get(f"{ADMIN}/featured", headers=admin)).json()

    assert len(page["items"]) == min(page["total"], 25)


async def test_featured_filters_by_slot_and_item(catalog_api: Api) -> None:
    admin = await staff(catalog_api)
    path = f"{ADMIN}/featured"
    everything, _ = await read_all(catalog_api, path, admin, {"limit": 100})
    entry = everything[0]

    in_slot, slot_total = await read_all(catalog_api, path, admin, {"slot": entry["slot"], "limit": 1})
    of_item, _ = await read_all(
        catalog_api, path, admin, {"slot": entry["slot"], "item_id": entry["item_id"]}
    )
    unknown = await catalog_api.client.get(path, headers=admin, params={"item_id": "no_such_food"})
    bad_slot = await catalog_api.client.get(path, headers=admin, params={"slot": "home"})
    first = (await catalog_api.client.get(path, headers=admin, params={"limit": 1})).json()
    other_filter = await catalog_api.client.get(
        path, headers=admin, params={"slot": entry["slot"], "limit": 1, "cursor": first["next_cursor"]}
    )

    assert all(f["item_name"] for f in everything)
    assert in_slot == [f for f in everything if f["slot"] == entry["slot"]]
    assert slot_total == len(in_slot)
    assert of_item == [f for f in in_slot if f["item_id"] == entry["item_id"]]
    assert unknown.json() == {"items": [], "next_cursor": None, "total": 0}
    assert list(bad_slot.json()["error"]["fields"]) == ["slot"]
    assert_cursor_refused(other_filter)
