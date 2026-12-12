"""The admin's 3D model versions (API.md §19 `anatomy.*`): GLB uploads (presigned PUT → complete → poll),
drafts, mesh mapping, decisions on lost meshes, publish, rollback and draft delete."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Path

from app.api.deps import AnatomyVersionsServiceDep, CurrentUser, UploadsServiceDep, admin_access
from app.schemas.admin_assets import (
    Body,
    DiffRequest,
    GlbUploadRequest,
    LossDecision,
    ManifestView,
    MeshMapping,
    ModelState,
    ModelVersion,
    VersionDiff,
)
from app.schemas.uploads import Upload

router = APIRouter(prefix="/api/v1/admin/anatomy", tags=["admin"])

BodyPath = Annotated[Body, Path()]
VersionPath = Annotated[int, Path(ge=1, le=2**31 - 1)]
GLB_PURPOSES = ("anatomy_glb",)


@router.get("/models", dependencies=admin_access("anatomy", "view"))
async def models(anatomy: AnatomyVersionsServiceDep) -> dict[str, ModelState]:
    """By body: `male`, `female`."""
    return await anatomy.states()


@router.get("/{body}/versions/{version}/manifest", dependencies=admin_access("anatomy", "view"))
async def manifest(body: BodyPath, version: VersionPath, anatomy: AnatomyVersionsServiceDep) -> ManifestView:
    return await anatomy.manifest(body, version)


@router.post("/{body}/versions/{version}/diff", status_code=200, dependencies=admin_access("anatomy", "view"))
async def diff(
    body: BodyPath, version: VersionPath, request: DiffRequest, anatomy: AnatomyVersionsServiceDep
) -> VersionDiff:
    """Against the live version; `mapping` (an open form) stands in for the saved one."""
    return await anatomy.diff(body, version, request.mapping)


@router.post("/{body}/uploads", status_code=201, dependencies=admin_access("anatomy", "create"))
async def start_upload(
    body: BodyPath, request: GlbUploadRequest, anatomy: AnatomyVersionsServiceDep, caller: CurrentUser
) -> Upload:
    """PUT the file to `upload_url` with `upload_headers`, then
    `POST /v1/admin/anatomy/uploads/{id}/complete`. 409 `draft_exists` while the body has a draft; 422
    `size` over the `uploads` setting."""
    return await anatomy.start_upload(caller, body, request)


@router.post("/uploads/{upload_id}/complete", status_code=202, dependencies=admin_access("anatomy", "create"))
async def complete_upload(upload_id: uuid.UUID, uploads: UploadsServiceDep, caller: CurrentUser) -> Upload:
    return await uploads.complete(caller.user.id, upload_id, GLB_PURPOSES)


@router.get("/uploads/{upload_id}", dependencies=admin_access("anatomy", "create"))
async def get_upload(upload_id: uuid.UUID, uploads: UploadsServiceDep, caller: CurrentUser) -> Upload:
    """`result` is the admin's GlbUploadResult when `ready` (a draft was made) or rejected with
    `duplicate_meshes`."""
    return await uploads.get(caller.user.id, upload_id, GLB_PURPOSES)


@router.put("/{body}/versions/{version}/mesh-mapping", dependencies=admin_access("anatomy", "edit"))
async def save_mesh_mapping(
    body: BodyPath,
    version: VersionPath,
    request: MeshMapping,
    anatomy: AnatomyVersionsServiceDep,
    caller: CurrentUser,
) -> ModelVersion:
    """The version's whole mapping. A draft, or the live version while there is no draft (else 409
    `not_editable`); 422 `mapping.<muscle id>` for an unknown muscle or a mesh not in the manifest or used
    twice."""
    return await anatomy.save_mapping(caller, body, version, request.mapping)


@router.post(
    "/{body}/versions/{version}/accept-loss", status_code=200, dependencies=admin_access("anatomy", "edit")
)
async def accept_loss(
    body: BodyPath,
    version: VersionPath,
    request: LossDecision,
    anatomy: AnatomyVersionsServiceDep,
    caller: CurrentUser,
) -> ModelVersion:
    """A draft only (409 `not_draft`); 404 when that muscle loses no mesh."""
    return await anatomy.accept_loss(caller, body, version, request.muscle_id)


@router.post(
    "/{body}/versions/{version}/publish", status_code=200, dependencies=admin_access("anatomy", "publish")
)
async def publish(
    body: BodyPath, version: VersionPath, anatomy: AnatomyVersionsServiceDep, caller: CurrentUser
) -> ModelState:
    """409 `not_draft`; 409 `needs_decision` (`details.needs`) while a muscle that loses meshes has no
    decision."""
    return await anatomy.publish(caller, body, version)


@router.post("/{body}/rollback", status_code=200, dependencies=admin_access("anatomy", "publish"))
async def rollback(body: BodyPath, anatomy: AnatomyVersionsServiceDep, caller: CurrentUser) -> ModelState:
    """Back to the last previous version; 409 `no_previous`."""
    return await anatomy.rollback(caller, body)


@router.delete("/{body}/versions/{version}", dependencies=admin_access("anatomy", "delete"))
async def delete_draft(
    body: BodyPath, version: VersionPath, anatomy: AnatomyVersionsServiceDep, caller: CurrentUser
) -> ModelState:
    """A draft only (409 `not_draft`); its number is never given out again."""
    return await anatomy.delete_draft(caller, body, version)
