"""Admin exercise media and 3D model versions (API.md §19 `media.*`, `anatomy.*`). Responses are the admin's
TypeScript types (src/shared/types/admin.ts `MediaSlot`, `ModelState`, `ModelVersion`; api/types.ts
`MediaRow`, `ManifestView`, `GlbUploadResult`; lib/domain/anatomy.ts `VersionDiff`), field names included."""

import datetime as dt
import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.admin import CamelModel
from app.schemas.admin_content import ContentStatus
from app.schemas.catalogue import Key, MediaStatus
from app.schemas.uploads import MB, VIDEO_MAX_MB, GlbType, ImageType, VideoType

MediaKind = Literal["image", "video"]
Body = Literal["male", "female"]
VersionStatus = Literal["current", "draft", "previous", "rolled_back"]
MeshName = Annotated[str, Field(min_length=1, max_length=120)]
# One Literal (not a union of two), so an unknown type is one problem at `content_type`.
MediaType = Literal[ImageType, VideoType]
# A muscle's meshes: a real model has a few per muscle.
MeshList = Annotated[list[MeshName], Field(max_length=200)]


class MediaUploadRequest(BaseModel):
    """No file name: only the bytes decide what it is. The size limit in force is checked per kind."""

    model_config = ConfigDict(extra="forbid")

    content_type: MediaType
    size: Annotated[int, Field(ge=1, le=VIDEO_MAX_MB * MB)]


class GlbUploadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content_type: GlbType
    size: Annotated[int, Field(ge=1)]


# --- media ---


class MediaFileVersion(BaseModel):
    version: int
    # Made by the server (`bench_press_video_v2.mp4`): no uploaded name is taken or kept.
    file_name: str
    size_mb: float
    uploaded: dt.datetime
    by: uuid.UUID | None


class AdminMediaSlot(BaseModel):
    status: MediaStatus
    current: MediaFileVersion | None
    history: list[MediaFileVersion]  # newest first


class AdminExerciseMedia(BaseModel):
    image: AdminMediaSlot
    video: AdminMediaSlot


class MediaRow(BaseModel):
    exercise_id: str
    name: str
    exercise_status: ContentStatus
    media: AdminExerciseMedia


# --- anatomy ---


class NoMeshDecision(BaseModel):
    names: list[str]
    partial: bool


class ModelVersion(CamelModel):
    version: int
    status: VersionStatus
    placeholder: bool
    uploaded: dt.datetime
    by: uuid.UUID | None
    size_mb: float | None
    file_name: str | None
    mesh_names: list[str]  # the manifest, in file order
    mapping: dict[str, list[str]]  # muscle id → mesh names (only muscles with meshes)
    no_mesh: dict[str, NoMeshDecision] = Field(alias="noMesh")


class ModelState(BaseModel):
    body: Body
    versions: list[ModelVersion]
    history: list[int]  # published before the live one, oldest first (a rollback goes to the last)
    last_version: int  # the highest number ever given out: never reused


class ManifestRow(BaseModel):
    mesh_name: str
    structure_id: str | None
    side: Literal["left", "right"] | None
    mapped_to: str | None
    layer: str | None


class ManifestView(BaseModel):
    model: Body
    version: int
    status: VersionStatus
    rows: list[ManifestRow]


class ManifestCheck(BaseModel):
    """A file's mesh names against the live manifest."""

    missing: list[str]  # in the live manifest, not in the file
    unknown: list[str]  # in the file, not in the live manifest
    duplicates: list[str]  # more than once in the file


class LostMuscle(BaseModel):
    id: str
    names: list[str]
    state: Literal["needs", "remapped", "no_mesh"]
    kept: list[str]
    partial: bool


class VersionDiff(CamelModel):
    added: list[str]
    removed: list[str]
    removed_unmapped: list[str] = Field(alias="removedUnmapped")
    lost: list[LostMuscle]
    needs: list[LostMuscle]


class MeshMapping(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mapping: dict[Key, MeshList] = Field(max_length=500)


class DiffRequest(BaseModel):
    """An open form's mapping instead of the saved one."""

    model_config = ConfigDict(extra="forbid")

    mapping: dict[Key, MeshList] | None = Field(default=None, max_length=500)


class LossDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    muscle_id: Key


CheckState = Literal["ok", "bad", "na", "info"]


class GlbChecks(BaseModel):
    type: CheckState
    size: CheckState
    unique: CheckState
    compare: CheckState


class GlbUploadResult(CamelModel):
    """An anatomy upload's `result` (GET /v1/admin/anatomy/uploads/{id}), when ready or refused for
    duplicate names. `file` and `message` stay the admin's own (it knows the file it sent)."""

    ok: bool
    model: Body
    live_version: int = Field(alias="liveVersion")
    version: int | None = None
    checks: GlbChecks
    duplicates: list[str] | None = None
    manifest: ManifestCheck
    diff: VersionDiff | None = None
