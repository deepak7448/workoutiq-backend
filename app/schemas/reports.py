"""`POST /v1/reports` (API.md §18): a person reports a content error, a bug or a coach answer."""

import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.admin import ReportType
from app.schemas.catalogue import Key

# The phone's version, as in `min_app_version` ("1.4.0").
APP_VERSION_PATTERN = r"^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$"


class NewReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: ReportType
    # content_error: the exercise, food or program (its catalogue id); a bug or coach answer has none.
    target_type: Literal["exercise", "food", "program"] | None = None
    target_id: Key | None = None
    # coach_answer: the person's own coach message.
    coach_message_id: uuid.UUID | None = None
    description: Annotated[str, Field(min_length=1, max_length=1000, pattern=r"^[^\x00]*$")]
    platform: Literal["android", "ios"]
    app_version: Annotated[str, Field(pattern=APP_VERSION_PATTERN)]


class ReportReceipt(BaseModel):
    id: uuid.UUID
