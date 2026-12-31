"""Admin exercise media (API.md §19 `media.*`). Responses are the admin's TypeScript types
(src/shared/types/admin.ts `MediaSlot`; api/types.ts `MediaRow`), field names included."""

import datetime as dt
import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.pagination import AdminOffsetParams
from app.schemas.admin import Order
from app.schemas.admin_content import ContentStatus
from app.schemas.catalogue import MediaStatus, SearchText
from app.schemas.uploads import MB, VIDEO_MAX_MB, VideoType

MediaKind = Literal["image", "video"]


class MediaList(AdminOffsetParams):
    q: SearchText | None = None  # part of the exercise name
    status: MediaStatus | None = None  # either slot has it
    sort: Literal["name", "image", "video"] = "name"
    order: Order = "asc"


class MediaSummary(BaseModel):
    """The Exercise media page's tiles, over the exercises `GET /v1/admin/media` lists."""

    total: int
    images_ready: int
    videos_ready: int


class VideoUploadRequest(BaseModel):
    """No file name: only the bytes decide what it is. The size limit in force is checked too."""

    model_config = ConfigDict(extra="forbid")

    content_type: VideoType
    size: Annotated[int, Field(ge=1, le=VIDEO_MAX_MB * MB)]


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
    preview_url: str | None = None


class AdminExerciseMedia(BaseModel):
    image: AdminMediaSlot
    video: AdminMediaSlot


class MediaRow(BaseModel):
    exercise_id: str
    name: str
    exercise_status: ContentStatus
    media: AdminExerciseMedia
