"""The AI coach (API.md §13)."""

import uuid
from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints, model_validator

from app.core.errors import invalid_field
from app.core.messages import FieldError
from app.schemas.catalogue import KEY_PATTERN

MAX_MESSAGE_CHARS = 1000


def storable(text: str) -> str:
    """Postgres text refuses NUL, and a lone surrogate (valid in JSON's \\u escapes) isn't UTF-8."""
    try:
        text.encode()
    except UnicodeEncodeError:
        raise invalid_field(FieldError.FIELD_INVALID) from None
    if "\x00" in text:
        raise invalid_field(FieldError.FIELD_INVALID)
    return text


class ChatRequest(BaseModel):
    """A typed message, or a tapped suggested prompt (coach.json `prompts`, one without a {placeholder}):
    exactly one of the two."""

    model_config = ConfigDict(extra="forbid")

    conversation_id: uuid.UUID | None = None  # none: a new conversation
    message: (
        Annotated[
            str,
            StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_MESSAGE_CHARS),
            AfterValidator(storable),
        ]
        | None
    ) = None
    prompt_id: Annotated[str, StringConstraints(max_length=40, pattern=KEY_PATTERN)] | None = None

    @model_validator(mode="after")
    def message_or_prompt(self) -> Self:
        if (self.message is None) == (self.prompt_id is None):
            raise invalid_field(FieldError.FIELD_INVALID)
        return self


class Conversation(BaseModel):
    id: uuid.UUID
    title: str | None
    created_at: datetime
    updated_at: datetime


class CoachMessage(BaseModel):
    id: uuid.UUID
    role: Literal["user", "assistant"]
    # `model`: an AI answer (the phone labels it "AI-generated · not medical advice") or the question it
    # answered; `self_harm` / `red_flag` / `safety`: coach.json's fixed reply; `error`: the answer failed.
    kind: Literal["model", "self_harm", "red_flag", "safety", "error"]
    prompt_id: str | None
    content: str
    created_at: datetime


class CoachUsage(BaseModel):
    today_messages: int  # model answers today (UTC); fixed safety replies don't count
    daily_limit: int
