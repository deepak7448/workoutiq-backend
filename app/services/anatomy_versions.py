"""The admin's 3D model versions (API.md §19 `anatomy.*`; PLAN.md v0.9 "Replacing a model"; the rules are the
admin's own, src/shared/lib/domain/anatomy.ts, checked again here):

- an upload (a GLB, checked by services/glb.py in the worker) becomes a draft whose manifest is the file's
  mesh names, diffed against the live version; duplicate names refuse it, new names start unmapped, and the
  live mapping is carried over for the names the file keeps. One draft per body at a time;
- a mapping uses each mesh of that version's manifest at most once; it can change on a draft, or on the live
  version while there is no draft;
- a muscle that would lose meshes needs a decision before publish: map it again, or accept the loss;
- publish makes the draft live (the old one becomes `previous`); rollback goes back to the last previous
  version (the live one becomes `rolled_back`); deleting a draft never frees its number.

Every write locks the body's row first, so one body's versions change one request at a time.
"""

import asyncio
import hashlib
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.storage import Storage
from app.core.errors import AppError, field_error, field_problem
from app.core.messages import ErrorCode, FieldError
from app.models.catalogue import AnatomyModel, MediaUpload
from app.repositories import admin_content
from app.repositories import anatomy as repo
from app.schemas import admin_assets as io
from app.schemas.uploads import MB, Upload
from app.services import audit
from app.services.admin.people import conflict
from app.services.auth import Caller
from app.services.file_checks import FileRefused, log_refusal, read_upload
from app.services.glb import glb_mesh_names
from app.services.meta import MetaService
from app.services.uploads import CheckTools, UploadsService, remove_files, staff_uploader, still_pending

BODIES = ("male", "female")
GLB_TYPE = "model/gltf-binary"
SIDE_SUFFIX = {"__l": "left", "__r": "right"}
Mapping = dict[str, list[str]]


def manifest_check(names: list[str], manifest: list[str]) -> io.ManifestCheck:
    """The admin's manifestDiff: missing (in the manifest, not the file), unknown (in the file, not the
    manifest), duplicates (more than once in the file), each in order and listed once."""
    in_manifest, in_file = set(manifest), set(names)
    seen: set[str] = set()
    duplicates: list[str] = []
    for name in names:
        if name in seen and name not in duplicates:
            duplicates.append(name)
        seen.add(name)
    return io.ManifestCheck(
        missing=[name for name in manifest if name not in in_file],
        unknown=list(dict.fromkeys(name for name in names if name not in in_manifest)),
        duplicates=duplicates,
    )


def live_of(state: io.ModelState) -> io.ModelVersion:
    return next(v for v in state.versions if v.status == "current")


def draft_of(state: io.ModelState) -> io.ModelVersion | None:
    return next((v for v in state.versions if v.status == "draft"), None)


def version_of(state: io.ModelState, number: int) -> io.ModelVersion:
    version = next((v for v in state.versions if v.version == number), None)
    if version is None:
        raise AppError(ErrorCode.NOT_FOUND)
    return version


def lost_state(mapped: list[str], live_names: list[str], partial: bool, accepted: Any) -> str:
    """`remapped` when given a mesh it didn't have; `no_mesh` when its loss was accepted for the same case
    (some meshes kept, or none); else it `needs` a decision."""
    if any(name not in live_names for name in mapped):
        return "remapped"
    if accepted and accepted.partial == partial:
        return "no_mesh"
    return "needs"


def version_diff(
    state: io.ModelState, version: io.ModelVersion, mapping: Mapping | None = None
) -> io.VersionDiff:
    """The admin's versionDiff: a version against the live one; `mapping` stands in for the saved one (an
    open form)."""
    live = live_of(state)
    mapping = version.mapping if mapping is None else mapping
    in_version, in_live = set(version.mesh_names), set(live.mesh_names)
    lost: list[io.LostMuscle] = []
    if version.version != live.version:
        for muscle, live_names in live.mapping.items():
            names = [name for name in live_names if name not in in_version]
            if not names:
                continue
            mapped = mapping.get(muscle, [])
            kept = [name for name in mapped if name in in_version]
            accepted = version.no_mesh.get(muscle)
            state_ = lost_state(mapped, live_names, bool(kept), accepted)
            lost.append(io.LostMuscle(id=muscle, names=names, state=state_, kept=kept, partial=bool(kept)))
    removed = [name for name in live.mesh_names if name not in in_version]
    lost_names = {name for item in lost for name in item.names}
    return io.VersionDiff(
        added=[name for name in version.mesh_names if name not in in_live],
        removed=removed,
        removed_unmapped=[name for name in removed if name not in lost_names],
        lost=lost,
        needs=[item for item in lost if item.state == "needs"],
    )


def check_mapping(mapping: Mapping, manifest: set[str], muscles: set[str]) -> None:
    """The admin's validateMeshMapping: known muscles, names from the version's manifest, each used once
    (422, path `mapping.<muscle id>`)."""
    fields: dict[str, dict[str, Any]] = {}
    used_by: dict[str, str] = {}
    for muscle, names in mapping.items():
        path = f"mapping.{muscle}"
        if muscle not in muscles:
            fields[path] = field_problem(FieldError.FIELD_INVALID)
            continue
        for name in names:
            if name not in manifest:
                fields[path] = field_problem(FieldError.MESH_NOT_IN_MANIFEST, mesh=name)
                break
            if name in used_by:
                fields[path] = field_problem(FieldError.MESH_ALREADY_USED, mesh=name, muscle=used_by[name])
                break
            used_by[name] = muscle
    if fields:
        raise AppError(ErrorCode.VALIDATION_FAILED, fields=fields)


def side_of(name: str) -> str | None:
    return SIDE_SUFFIX.get(name[-3:])


def structure_of(name: str, muscles: set[str]) -> str | None:
    """The muscle a mesh is named after (`trapezius__l` → `trapezius`), when there is one."""
    base = name[:-3] if side_of(name) else name
    return base if base in muscles else None


async def model_states(session: AsyncSession, bodies: tuple[str, ...]) -> dict[str, io.ModelState]:
    """Every version of each body, in four queries."""
    rows = await repo.versions(session, bodies)
    ids = [model.id for model, *_ in rows]
    names: dict[uuid.UUID, list[str]] = {model_id: [] for model_id in ids}
    mapping: dict[uuid.UUID, Mapping] = {model_id: {} for model_id in ids}
    for model_id, name, _, _, _, muscle in await repo.meshes(session, ids):
        names[model_id].append(name)
        if muscle:
            mapping[model_id].setdefault(muscle, []).append(name)
    no_mesh: dict[uuid.UUID, dict[str, io.NoMeshDecision]] = {model_id: {} for model_id in ids}
    for model_id, muscle, mesh_names, partial in await repo.decisions(session, ids):
        no_mesh[model_id][muscle] = io.NoMeshDecision(names=mesh_names, partial=partial)
    last = await repo.last_versions(session)
    states = {
        body: io.ModelState(body=body, versions=[], history=[], last_version=last.get(body, 0))
        for body in bodies
    }
    for model, size_bytes, file_name in rows:
        state = states[model.body]
        state.versions.append(
            io.ModelVersion(
                version=model.version,
                status=model.status,
                placeholder=model.placeholder,
                uploaded=model.created_at,
                by=model.uploaded_by,
                size_mb=None if size_bytes is None else round(size_bytes / MB, 2),
                file_name=file_name,
                mesh_names=names[model.id],
                mapping=mapping[model.id],
                no_mesh=no_mesh[model.id],
            )
        )
        if model.status == "previous":
            state.history.append(model.version)  # rows come oldest first
    return states


class AnatomyVersionsService:
    """Builds on the shared upload steps (UploadsService) for GLB files."""

    def __init__(self, uploads: UploadsService) -> None:
        self.uploads = uploads
        self.session = uploads.session

    # --- reads ---

    async def states(self) -> dict[str, io.ModelState]:
        return await model_states(self.session, BODIES)

    async def state(self, body: str) -> io.ModelState:
        return (await model_states(self.session, (body,)))[body]

    async def model(self, body: str, number: int) -> AnatomyModel:
        model = await repo.model(self.session, body, number)
        if model is None:
            raise AppError(ErrorCode.NOT_FOUND)
        return model

    async def manifest(self, body: str, number: int) -> io.ManifestView:
        """Rows in the file's order; the muscle a mesh is named after when there is one."""
        model = await self.model(body, number)
        muscles = set(await repo.muscle_ids(self.session))
        rows = [
            io.ManifestRow(
                mesh_name=name,
                structure_id=structure_of(name, muscles),
                side=side,
                layer=layer,
                mapped_to=muscle,
            )
            for _, name, side, layer, _, muscle in await repo.meshes(self.session, [model.id])
        ]
        return io.ManifestView(model=body, version=number, status=model.status, rows=rows)

    async def diff(self, body: str, number: int, mapping: Mapping | None) -> io.VersionDiff:
        state = await self.state(body)
        return version_diff(state, version_of(state, number), mapping)

    # --- writes ---

    async def start_upload(self, caller: Caller, body: str, request: io.GlbUploadRequest) -> Upload:
        """The size limit in force; one draft at a time (409 `draft_exists`: publish or delete it first)."""
        max_bytes = (await self.uploads.meta.uploads()).glb_max_mb * MB
        if request.size > max_bytes:
            raise field_error("size", FieldError.TOO_LARGE, max=max_bytes)
        if draft_of(await self.state(body)):
            raise conflict("draft_exists")
        target = {"body": body}
        return await self.uploads.stage(
            caller.user.id, "anatomy_glb", request.content_type, request.size, target
        )

    async def locked(self, body: str) -> io.ModelState:
        """The body's versions, locked until commit."""
        await repo.lock_body(self.session, body)
        return await self.state(body)

    async def save_mapping(self, caller: Caller, body: str, number: int, mapping: Mapping) -> io.ModelVersion:
        state = await self.locked(body)
        version = version_of(state, number)
        if not (version.status == "draft" or (version.status == "current" and draft_of(state) is None)):
            raise conflict("not_editable")
        muscles = await repo.muscle_ids(self.session)
        check_mapping(mapping, set(version.mesh_names), set(muscles))
        model = await self.model(body, number)
        meshes = await repo.mesh_ids(self.session, model.id)
        pairs = [(meshes[name], muscles[muscle]) for muscle, names in mapping.items() for name in names]
        await repo.replace_mapping(self.session, model.id, pairs)
        # The seed then leaves its meshes and mapping alone.
        model.updated_by, model.admin_edited_at = caller.user.id, datetime.now(UTC)
        await self.done(caller, "anatomy.mapping_edit", body, number, live=version.status == "current")
        return version_of(await self.state(body), number)

    async def accept_loss(self, caller: Caller, body: str, number: int, muscle: str) -> io.ModelVersion:
        state = await self.locked(body)
        version = version_of(state, number)
        if version.status != "draft":
            raise conflict("not_draft")
        lost = next((item for item in version_diff(state, version).lost if item.id == muscle), None)
        if lost is None:
            raise AppError(ErrorCode.NOT_FOUND)
        await repo.save_decision(
            self.session,
            model_id=(await self.model(body, number)).id,
            muscle_id=(await repo.muscle_ids(self.session))[muscle],
            mesh_names=lost.names,
            partial=lost.partial,
            decided_by=caller.user.id,
            decided_at=datetime.now(UTC),
        )
        await self.done(caller, "anatomy.mapping_edit", body, number, live=False)
        return version_of(await self.state(body), number)

    async def publish(self, caller: Caller, body: str, number: int) -> io.ModelState:
        state = await self.locked(body)
        version = version_of(state, number)
        if version.status != "draft":
            raise conflict("not_draft")
        needs = version_diff(state, version).needs
        if needs:
            raise conflict("needs_decision", needs=[item.model_dump() for item in needs])
        draft = await self.model(body, number)
        await self.swap(await self.model(body, live_of(state).version), "previous", draft)
        draft.published_at = datetime.now(UTC)
        await self.done(caller, "anatomy.publish", body, number, live=True)
        return await self.state(body)

    async def rollback(self, caller: Caller, body: str) -> io.ModelState:
        state = await self.locked(body)
        if not state.history:
            raise conflict("no_previous")
        target = state.history[-1]
        await self.swap(
            await self.model(body, live_of(state).version), "rolled_back", await self.model(body, target)
        )
        await self.done(caller, "anatomy.rollback", body, target, live=True)
        return await self.state(body)

    async def swap(self, live: AnatomyModel, live_becomes: str, new_live: AnatomyModel) -> None:
        """Two steps: only one version of a body may be current at any moment (a unique index)."""
        live.status = live_becomes
        await self.session.flush()
        new_live.status = "current"
        await self.session.flush()

    async def delete_draft(self, caller: Caller, body: str, number: int) -> io.ModelState:
        state = await self.locked(body)
        if version_of(state, number).status != "draft":
            raise conflict("not_draft")
        object_key = await repo.delete_model(self.session, (await self.model(body, number)).id)
        # anatomy_bodies.last_version keeps the number: it is never given out again.
        await self.done(caller, "anatomy.delete_draft", body, number, live=False)
        if object_key:
            await remove_files(self.uploads.storage, object_key)
        return await self.state(body)

    async def done(self, caller: Caller, action: str, body: str, number: int, live: bool) -> None:
        """The audit row, a new catalogue version when what phones see changed, one commit."""
        await audit.record(
            self.session,
            actor_user_id=caller.user.id,
            actor_role=caller.role,
            action=action,
            target_type="anatomy",
            target_id=body,
            target_version=number,
        )
        if live:
            await admin_content.bump_catalog_version(self.session)
        await self.session.commit()


# --- the worker's check ---


def refused_result(body: str, live: io.ModelVersion, check: io.ManifestCheck) -> dict[str, Any]:
    checks = io.GlbChecks(type="ok", size="ok", unique="bad", compare="na")
    result = io.GlbUploadResult(
        ok=False,
        model=body,
        live_version=live.version,
        checks=checks,
        duplicates=check.duplicates,
        manifest=check,
    )
    return result.model_dump(mode="json", by_alias=True)


async def check_glb(session: AsyncSession, tools: CheckTools, row: MediaUpload) -> list[str]:
    """pending → ready (a new draft; `result` is the admin's GlbUploadResult) | rejected. Duplicate names
    are rejected with the check in `result`, so the admin can list them. Before a draft is made, the
    uploader must still be active staff allowed to upload models."""
    body = row.target_ref["body"]
    max_bytes = (await MetaService(session, tools.configuration).uploads()).glb_max_mb * MB
    await session.commit()  # no transaction open during the file check
    try:
        data = await read_upload(tools.storage, row.staging_key, max_bytes)
        names = await asyncio.to_thread(glb_mesh_names, data)
    except FileRefused as refused:
        if await still_pending(session, row):
            row.status, row.reason = "rejected", refused.reason
        return []
    if not await still_pending(session, row):
        return []
    role = await staff_uploader(session, tools.rbac, row, "anatomy")
    if role is None:
        row.status, row.reason = "rejected", ErrorCode.FORBIDDEN
        return []
    counter = await repo.lock_body(session, body)
    state = (await model_states(session, (body,)))[body]
    live = live_of(state)
    check = manifest_check(names, live.mesh_names)
    if check.duplicates:
        log_refusal(FileRefused(ErrorCode.DUPLICATE_MESHES), data)
        row.status, row.reason = "rejected", ErrorCode.DUPLICATE_MESHES
        row.result = refused_result(body, live, check)
        return []
    if counter is None or draft_of(state):
        row.status, row.reason = "rejected", ErrorCode.CONFLICT  # a draft was made meanwhile
        return []
    counter.last_version += 1
    draft = await keep_draft(session, tools.storage, row, data, counter.last_version, names, live)
    await audit.record(
        session,
        actor_user_id=row.user_id,
        actor_role=role,
        action="anatomy.upload",
        target_type="anatomy",
        target_id=body,
        target_version=draft.version,
    )
    diff = version_diff(state, draft)
    result = io.GlbUploadResult(
        ok=True,
        model=body,
        live_version=live.version,
        version=draft.version,
        checks=io.GlbChecks(
            type="ok", size="ok", unique="ok", compare="info" if diff.added or diff.removed else "ok"
        ),
        manifest=check,
        diff=diff,
    )
    row.status, row.result = "ready", result.model_dump(mode="json", by_alias=True)
    return []


async def keep_draft(
    session: AsyncSession,
    storage: Storage,
    row: MediaUpload,
    data: bytes,
    number: int,
    names: list[str],
    live: io.ModelVersion,
) -> io.ModelVersion:
    """Stores the file and adds the draft: its manifest (side, layer and category from the live version's
    mesh of the same name, else the side from the name) and the live mapping of the names it keeps."""
    body = row.target_ref["body"]
    object_key = f"anatomy/{body}/{uuid.uuid4()}.glb"
    await storage.write(object_key, data, GLB_TYPE)
    model = await repo.add_model(
        session,
        # `_upload_` keeps it apart from the seed's keys (app/seed/read.py refuses them there).
        key=f"{body}_upload_v{number}",
        body=body,
        version=number,
        status="draft",
        placeholder=False,
        display_name=f"{body.capitalize()} model v{number}",
        format="glb",
        generated_at=datetime.now(UTC),
        generator="admin upload",
        uploaded_by=row.user_id,
    )
    file = await repo.add_file(
        session,
        anatomy_model_id=model.id,
        version=number,
        bucket="private",
        object_key=object_key,
        file_name=f"{body}_v{number}.glb",
        content_type=GLB_TYPE,
        size_bytes=len(data),
        sha256=(await asyncio.to_thread(hashlib.sha256, data)).digest(),
        uploaded_by=row.user_id,
    )
    model.glb_file_id = file.id
    live_model = await repo.model(session, body, live.version)
    assert live_model is not None  # noqa: S101  (the live version was just read under the lock)
    known = {
        name: (side, layer, category)
        for _, name, side, layer, category, _ in await repo.meshes(session, [live_model.id])
    }
    mesh_rows = []
    for position, name in enumerate(names):
        side, layer, category = known.get(name, (side_of(name), None, None))
        mesh_rows.append(
            {
                "model_id": model.id,
                "mesh_name": name,
                "position": position,
                "side": side,
                "layer": layer,
                "category": category,
            }
        )
    mesh_ids = await repo.add_meshes(session, mesh_rows)
    mapping = {muscle: [n for n in mapped if n in mesh_ids] for muscle, mapped in live.mapping.items()}
    mapping = {muscle: mapped for muscle, mapped in mapping.items() if mapped}
    muscles = await repo.muscle_ids(session)
    pairs = [(mesh_ids[name], muscles[muscle]) for muscle, mapped in mapping.items() for name in mapped]
    await repo.replace_mapping(session, model.id, pairs)
    return io.ModelVersion(
        version=number,
        status="draft",
        placeholder=False,
        uploaded=model.created_at,
        by=row.user_id,
        size_mb=round(len(data) / MB, 2),
        file_name=file.file_name,
        mesh_names=names,
        mapping=mapping,
        no_mesh={},
    )
