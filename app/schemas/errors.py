from typing import Any

from pydantic import BaseModel


class FieldError(BaseModel):
    key: str
    params: dict[str, Any]


class ErrorBody(BaseModel):
    code: str
    message_key: str
    params: dict[str, Any]
    fields: dict[str, FieldError]
    details: dict[str, Any]
    request_id: str | None


class ErrorResponse(BaseModel):
    """The one error format (ARCHITECTURE §12), for the OpenAPI document."""

    error: ErrorBody
