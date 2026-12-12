"""The admin's 3D model versions (API.md §19 `anatomy.*`; PLAN.md v0.9 "Replacing a model"): GLB uploads
become drafts, mesh mapping, decisions on lost meshes, publish, rollback, draft delete, and version numbers
that are never reused."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, text, update

from app.core.config import Settings
from app.models.auth import User, UserRole
from app.models.catalogue import AnatomyModel
from app.seed.read import read_seed
from app.seed.report import SeedError
from app.services.glb import MAX_MESHES
from tests.admin.helpers import audit_actions, staff
from tests.conftest import Api
from tests.glb_files import model_glb
from tests.integration.test_seed import data_copy, edit_json
from tests.integration.test_uploads import run_check

pytestmark = pytest.mark.integration

ANATOMY = "/api/v1/admin/anatomy"


def fixtures(settings: Settings) -> dict[str, dict[str, Any]]:
    """anatomy_manifest.json `upload_fixtures`, read in place, by id."""
    data = json.loads((settings.seed_data_dir / "anatomy_manifest.json").read_text())
    return {item["fixture_id"]: item for item in data["upload_fixtures"]["fixtures"]}


async def completed(api: Api, headers: dict[str, str], data: bytes, body: str = "male") -> str:
    """Start, PUT, complete: the upload waits for the worker. Returns its id."""
    started = await api.client.post(
        f"{ANATOMY}/{body}/uploads",
        headers=headers,
        json={"content_type": "model/gltf-binary", "size": len(data)},
    )
    assert started.status_code == 201, started.text
    upload_id: str = started.json()["id"]
    await api.storage.write(f"staging/{upload_id}", data, "model/gltf-binary")
    done = await api.client.post(f"{ANATOMY}/uploads/{upload_id}/complete", headers=headers)
    assert done.status_code == 202
    return upload_id


async def upload(api: Api, headers: dict[str, str], data: bytes, body: str = "male") -> dict[str, Any]:
    """Start, PUT, complete, then the worker's check. Returns the final Upload."""
    upload_id = await completed(api, headers, data, body)
    await run_check(api, upload_id)
    result: dict[str, Any] = (await api.client.get(f"{ANATOMY}/uploads/{upload_id}", headers=headers)).json()
    return result


async def male(api: Api, headers: dict[str, str]) -> dict[str, Any]:
    state: dict[str, Any] = (await api.client.get(f"{ANATOMY}/models", headers=headers)).json()["male"]
    return state


def by_version(state: dict[str, Any]) -> dict[int, str]:
    return {v["version"]: v["status"] for v in state["versions"]}


def reason(response: Any) -> str:
    assert response.status_code == 409, response.text
    return str(response.json()["error"]["details"]["reason"])


async def test_models_show_the_seed_placeholder_as_live(catalog_api: Api, settings: Settings) -> None:
    support = await staff(catalog_api, "support")

    state = await male(catalog_api, support)

    (live,) = state["versions"]
    assert (live["version"], live["status"], live["placeholder"]) == (1, "current", True)
    assert (state["history"], state["last_version"]) == ([], 1)
    assert live["mesh_names"] == fixtures(settings)["valid"]["mesh_names"]  # the file's order
    assert live["mapping"]["biceps_long_head"] == ["biceps_long_head__l", "biceps_long_head__r"]
    assert live["noMesh"] == {}
    manifest = (await catalog_api.client.get(f"{ANATOMY}/male/versions/1/manifest", headers=support)).json()
    assert manifest["rows"][0] == {
        "mesh_name": "pectoralis_major_clavicular__l",
        "structure_id": "pectoralis_major_clavicular",
        "side": "left",
        "mapped_to": "pectoralis_major_clavicular",
        "layer": "superficial",
    }


@pytest.mark.parametrize(
    "fixture_id", ["valid", "missing_meshes", "unknown_meshes", "duplicates", "renamed_meshes"]
)
async def test_upload_fixtures_give_the_admin_mocks_results(
    edited_catalog: Api, settings: Settings, fixture_id: str
) -> None:
    """The same check the admin's mock runs (api-assets.ts uploadGlb, manifestDiff), on real GLB files made
    from the fixtures' names."""
    api = edited_catalog
    admin = await staff(api)
    fixture = fixtures(settings)[fixture_id]

    result = await upload(api, admin, model_glb(fixture["mesh_names"]))

    check = result["result"]
    assert check["manifest"] == fixture["expected"]
    assert (check["model"], check["liveVersion"]) == ("male", 1)
    if fixture_id == "duplicates":
        assert (result["status"], result["reason"]) == ("rejected", "duplicate_meshes")
        assert check["ok"] is False
        assert check["duplicates"] == ["deltoid_lateral__l"]
        assert check["checks"] == {"type": "ok", "size": "ok", "unique": "bad", "compare": "na"}
        assert by_version(await male(api, admin)) == {1: "current"}
        return
    changed = bool(fixture["expected"]["missing"] or fixture["expected"]["unknown"])
    assert result["status"] == "ready"
    assert (check["ok"], check["version"]) == (True, 2)
    assert check["checks"] == {
        "type": "ok",
        "size": "ok",
        "unique": "ok",
        "compare": "info" if changed else "ok",
    }
    assert check["diff"]["added"] == fixture["expected"]["unknown"]
    assert check["diff"]["removed"] == fixture["expected"]["missing"]
    draft = next(v for v in (await male(api, admin))["versions"] if v["version"] == 2)
    assert draft["status"] == "draft"
    assert draft["mesh_names"] == fixture["mesh_names"]
    assert draft["file_name"] == "male_v2.glb"


async def test_renamed_meshes_need_decisions_before_publish(edited_catalog: Api, settings: Settings) -> None:
    api = edited_catalog
    admin = await staff(api)
    names = fixtures(settings)["renamed_meshes"]["mesh_names"]
    await upload(api, admin, model_glb(names))
    version_before = (await api.client.get("/api/v1/meta/catalog")).json()["catalog_version"]

    blocked = await api.client.post(f"{ANATOMY}/male/versions/2/publish", headers=admin)

    assert reason(blocked) == "needs_decision"
    needs = blocked.json()["error"]["details"]["needs"]
    assert {(n["id"], tuple(n["names"]), n["partial"]) for n in needs} == {
        ("trapezius", ("trapezius__l",), True),
        ("gluteus_maximus", ("gluteus_maximus__r",), True),
    }

    draft = next(v for v in (await male(api, admin))["versions"] if v["version"] == 2)
    mapping = draft["mapping"] | {"trapezius": ["trapezius_left", "trapezius__r"]}
    saved = await api.client.put(
        f"{ANATOMY}/male/versions/2/mesh-mapping", headers=admin, json={"mapping": mapping}
    )
    accepted = await api.client.post(
        f"{ANATOMY}/male/versions/2/accept-loss", headers=admin, json={"muscle_id": "gluteus_maximus"}
    )
    diff = (await api.client.post(f"{ANATOMY}/male/versions/2/diff", headers=admin, json={})).json()
    published = await api.client.post(f"{ANATOMY}/male/versions/2/publish", headers=admin)

    assert saved.status_code == 200, saved.text
    assert saved.json()["mapping"]["trapezius"] == ["trapezius_left", "trapezius__r"]  # manifest order
    assert accepted.json()["noMesh"]["gluteus_maximus"] == {"names": ["gluteus_maximus__r"], "partial": True}
    assert {item["id"]: item["state"] for item in diff["lost"]} == {
        "trapezius": "remapped",
        "gluteus_maximus": "no_mesh",
    }
    assert diff["needs"] == []
    assert published.status_code == 200, published.text
    assert by_version(published.json()) == {
        1: "previous",
        2: "current",
    }
    assert published.json()["history"] == [1]
    phone = (await api.client.get("/api/v1/anatomy/models")).json()
    assert {m["body"]: m["version"] for m in phone} == {"male": 2, "female": 1}
    assert (await api.client.get("/api/v1/meta/catalog")).json()[
        "catalog_version"
    ] == version_before + 1  # publish only
    assert [(row[0], row[2]) for row in await audit_actions(api)] == [
        ("anatomy.upload", "male"),
        ("anatomy.mapping_edit", "male"),
        ("anatomy.mapping_edit", "male"),
        ("anatomy.publish", "male"),
    ]


async def test_a_mapping_uses_the_versions_own_meshes_once(edited_catalog: Api, settings: Settings) -> None:
    api = edited_catalog
    admin = await staff(api)
    await upload(api, admin, model_glb(fixtures(settings)["renamed_meshes"]["mesh_names"]))
    url = f"{ANATOMY}/male/versions/2/mesh-mapping"

    not_in_file = await api.client.put(url, headers=admin, json={"mapping": {"trapezius": ["trapezius__l"]}})
    twice = await api.client.put(
        url,
        headers=admin,
        json={"mapping": {"trapezius": ["trapezius__r"], "rhomboid_major": ["trapezius__r"]}},
    )
    unknown_muscle = await api.client.put(url, headers=admin, json={"mapping": {"no_such_muscle": []}})
    live_locked = await api.client.put(
        f"{ANATOMY}/male/versions/1/mesh-mapping", headers=admin, json={"mapping": {}}
    )

    assert not_in_file.json()["error"]["fields"] == {
        "mapping.trapezius": {"key": "errors.mesh_not_in_manifest", "params": {"mesh": "trapezius__l"}}
    }
    assert twice.json()["error"]["fields"] == {
        "mapping.rhomboid_major": {
            "key": "errors.mesh_already_used",
            "params": {"mesh": "trapezius__r", "muscle": "trapezius"},
        }
    }
    assert unknown_muscle.json()["error"]["fields"]["mapping.no_such_muscle"]["key"] == "errors.field_invalid"
    assert reason(live_locked) == "not_editable"
    assert [row[0] for row in await audit_actions(api)] == ["anatomy.upload"]


async def test_the_live_mapping_is_editable_while_there_is_no_draft(
    catalog_api: Api, edited_catalog: Api
) -> None:
    api = edited_catalog
    admin = await staff(api)
    state = await male(api, admin)
    mapping = state["versions"][0]["mapping"] | {"trapezius": ["trapezius__l"]}  # one side only

    saved = await api.client.put(
        f"{ANATOMY}/male/versions/1/mesh-mapping", headers=admin, json={"mapping": mapping}
    )

    assert saved.json()["mapping"]["trapezius"] == ["trapezius__l"]
    trapezius = (await api.client.get("/api/v1/muscles/trapezius")).json()
    assert trapezius["meshes"]["male"] == ["trapezius__l"]


async def test_rollback_and_draft_delete_never_reuse_a_number(
    edited_catalog: Api, settings: Settings
) -> None:
    api = edited_catalog
    admin = await staff(api)
    valid = model_glb(fixtures(settings)["valid"]["mesh_names"])
    await upload(api, admin, valid)
    await api.client.post(f"{ANATOMY}/male/versions/2/publish", headers=admin)

    current = await api.client.delete(f"{ANATOMY}/male/versions/2", headers=admin)
    rolled = await api.client.post(f"{ANATOMY}/male/rollback", headers=admin)
    again = await api.client.post(f"{ANATOMY}/male/rollback", headers=admin)
    await upload(api, admin, valid)
    second_draft = await api.client.post(
        f"{ANATOMY}/male/uploads",
        headers=admin,
        json={"content_type": "model/gltf-binary", "size": len(valid)},
    )
    deleted = await api.client.delete(f"{ANATOMY}/male/versions/3", headers=admin)
    after = await upload(api, admin, valid)

    assert reason(current) == "not_draft"
    assert by_version(rolled.json()) == {1: "current", 2: "rolled_back"}
    assert rolled.json()["history"] == []
    assert reason(again) == "no_previous"
    assert reason(second_draft) == "draft_exists"
    assert by_version(deleted.json()) == {1: "current", 2: "rolled_back"}
    assert deleted.json()["last_version"] == 3
    assert after["result"]["version"] == 4
    glbs = [key for key in api.storage.objects if key.startswith("anatomy/")]
    assert len(glbs) == 2  # v2 and v4; v3's file went with its draft
    assert [row[0] for row in await audit_actions(api)] == [
        "anatomy.upload",
        "anatomy.publish",
        "anatomy.rollback",
        "anatomy.upload",
        "anatomy.delete_draft",
        "anatomy.upload",
    ]


async def test_a_bad_file_makes_no_draft(edited_catalog: Api) -> None:
    api = edited_catalog
    admin = await staff(api)

    with_uri = await upload(api, admin, model_glb(["a"], images=[{"uri": "https://example.com/x.png"}]))
    not_glb = await upload(api, admin, b"PK\x03\x04" + b"\0" * 40)
    too_big = await api.client.post(
        f"{ANATOMY}/male/uploads",
        headers=admin,
        json={"content_type": "model/gltf-binary", "size": 25 * 2**20 + 1},
    )

    assert (with_uri["status"], with_uri["reason"]) == ("rejected", "file_type_not_allowed")
    assert not_glb["reason"] == "file_type_not_allowed"
    assert too_big.json()["error"]["fields"]["size"]["key"] == "errors.too_large"
    state = await male(api, admin)
    assert (by_version(state), state["last_version"]) == ({1: "current"}, 1)
    assert not [key for key in api.storage.objects if key.startswith(("anatomy/", "staging/"))]


async def test_a_draft_made_while_the_file_waited_refuses_it(edited_catalog: Api, settings: Settings) -> None:
    """Both uploads started before either became a draft; the second check finds the first's draft."""
    api = edited_catalog
    admin = await staff(api)
    valid = model_glb(fixtures(settings)["valid"]["mesh_names"])
    first = await completed(api, admin, valid)
    second = await completed(api, admin, valid)

    await run_check(api, second)
    await run_check(api, first)

    late = (await api.client.get(f"{ANATOMY}/uploads/{first}", headers=admin)).json()
    assert (late["status"], late["reason"]) == ("rejected", "conflict")
    assert by_version(await male(api, admin)) == {1: "current", 2: "draft"}


@pytest.mark.parametrize(
    "lost_access",
    [update(User).values(status="suspended"), update(UserRole).values(role="content_editor")],
    ids=["suspended", "no_permission"],  # content editors may only view models
)
async def test_a_model_from_someone_who_lost_access_is_dropped(
    edited_catalog: Api, settings: Settings, lost_access: Any
) -> None:
    api = edited_catalog
    admin = await staff(api)
    upload_id = await completed(api, admin, model_glb(fixtures(settings)["valid"]["mesh_names"]))
    async with api.db() as db:
        await db.execute(lost_access)
        await db.commit()

    await run_check(api, upload_id)

    other = await staff(api, "admin", "boss@example.com")
    assert by_version(await male(api, other)) == {1: "current"}
    async with api.db() as db:
        assert await db.scalar(text("SELECT reason FROM media_uploads")) == "forbidden"
    assert not any(key.startswith("anatomy/") for key in api.storage.objects)


async def test_a_model_with_the_most_meshes_allowed_is_kept(edited_catalog: Api) -> None:
    """Its manifest is one INSERT; asyncpg allows 32,767 parameters."""
    api = edited_catalog
    admin = await staff(api)

    result = await upload(api, admin, model_glb([f"mesh_{i}" for i in range(MAX_MESHES)]))

    assert result["status"] == "ready", result
    manifest = (await api.client.get(f"{ANATOMY}/male/versions/2/manifest", headers=admin)).json()
    assert len(manifest["rows"]) == MAX_MESHES


async def test_two_publishes_at_once_give_one_409(edited_catalog: Api, settings: Settings) -> None:
    """Both wait on the body's lock (seen in pg_stat_activity); the second then finds no draft."""
    api = edited_catalog
    admin = await staff(api)
    await upload(api, admin, model_glb(fixtures(settings)["valid"]["mesh_names"]))
    url = f"{ANATOMY}/male/versions/2/publish"
    async with api.app.state.engine.connect() as holder:
        transaction = await holder.begin()
        await holder.execute(text("SELECT 1 FROM anatomy_bodies WHERE body = 'male' FOR UPDATE"))
        publishes = [asyncio.create_task(api.client.post(url, headers=admin)) for _ in range(2)]
        await backends_waiting_on_locks(api, 2)
        await transaction.commit()
        responses = await asyncio.gather(*publishes)

    assert sorted(r.status_code for r in responses) == [200, 409]
    assert reason(next(r for r in responses if r.status_code == 409)) == "not_draft"
    assert [row[0] for row in await audit_actions(api)] == ["anatomy.upload", "anatomy.publish"]


async def backends_waiting_on_locks(api: Api, count: int) -> None:
    async with asyncio.timeout(5):
        while True:
            async with api.app.state.engine.connect() as conn:  # a new snapshot of the statistics each time
                waiting = await conn.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity"
                        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
                    )
                )
            if waiting >= count:
                return
            await asyncio.sleep(0.02)


async def test_uploaded_versions_have_keys_the_seed_cannot_use(
    edited_catalog: Api, settings: Settings, tmp_path: Path
) -> None:
    api = edited_catalog
    admin = await staff(api)
    await upload(api, admin, model_glb(fixtures(settings)["valid"]["mesh_names"]))
    copy = data_copy(settings, tmp_path)
    edit_json(
        copy / "anatomy_manifest.json", lambda data: data["models"][0].update(model_id="male_upload_v2")
    )

    async with api.db() as db:
        assert await db.scalar(select(AnatomyModel.key).where(AnatomyModel.version == 2)) == "male_upload_v2"
    with pytest.raises(SeedError) as error:
        read_seed(copy)
    assert (
        "anatomy_manifest.json[male_upload_v2]: ids with '_upload_v' are the admin's" in error.value.problems
    )
