"""The one error format for both apps (ARCHITECTURE §12).

Every non-2xx body is `{"error": {code, message_key, params, fields, details, request_id}}`. `message_key` and
`fields[].key` are copy keys that the apps translate; the server never sends display text.
"""

import traceback
from collections.abc import Mapping, Sequence
from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic_core import PydanticCustomError
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from sqlalchemy.exc import InterfaceError, OperationalError
from starlette.exceptions import HTTPException

from app.core.messages import ERRORS, FIELD_TEXT, ErrorCode, FieldError
from app.middleware.security_headers import CSP, SECURITY_HEADERS

FieldErrors = dict[str, dict[str, Any]]

# Pydantic error types → our copy keys. Custom types raised by our validators (PydanticCustomError) are
# already copy keys and pass through; anything else is a generic "invalid".
PYDANTIC_FIELD_KEYS = {
    "missing": FieldError.FIELD_REQUIRED,
    "string_too_short": FieldError.TOO_SHORT,
    "string_too_long": FieldError.TOO_LONG,
    "greater_than_equal": FieldError.TOO_SMALL,
    "less_than_equal": FieldError.TOO_LARGE,
    "value_error": FieldError.FIELD_INVALID,
}
# Pydantic's limit names → the two the copy uses (API.md §2), e.g. `{"le": 3600}` → `{"max": 3600}`.
LIMIT_PARAMS = {"min_length": "min", "ge": "min", "gt": "min", "max_length": "max", "le": "max", "lt": "max"}
# Raised by our validators through invalid_field(), so pydantic's error type is our key.
CUSTOM_FIELD_KEYS = {
    FieldError.FIELD_REQUIRED,
    FieldError.TOO_SMALL,
    FieldError.TOO_LARGE,
    FieldError.PASSWORD_TOO_SHORT,
    FieldError.PASSWORD_TOO_LONG,
    FieldError.PASSWORD_COMMON,
    FieldError.AGE_UNDER_18,
    FieldError.EMAIL_INVALID,
}
# The database or Redis can't be reached (or the database refused for a passing reason such as a deadlock):
# 503, which the phone retries. OSError covers refused and timed-out connections.
OUTAGE_ERRORS: tuple[type[Exception], ...] = (
    OSError,
    OperationalError,
    InterfaceError,
    RedisConnectionError,
    RedisTimeoutError,
)
OUTAGE_RETRY_AFTER_S = 5
# Errors raised by the framework (unknown path, wrong method, …) by status.
STATUS_CODES = {
    400: ErrorCode.BAD_REQUEST,
    401: ErrorCode.UNAUTHENTICATED,
    403: ErrorCode.FORBIDDEN,
    404: ErrorCode.NOT_FOUND,
    405: ErrorCode.METHOD_NOT_ALLOWED,
    409: ErrorCode.CONFLICT,
    413: ErrorCode.PAYLOAD_TOO_LARGE,
    415: ErrorCode.UNSUPPORTED_MEDIA_TYPE,
    422: ErrorCode.VALIDATION_FAILED,
    429: ErrorCode.RATE_LIMITED,
}


class AppError(Exception):
    """Raised by services and dependencies; the handler turns it into the error body. The status comes
    from the code (app/core/messages.py), so the two can't disagree."""

    def __init__(
        self,
        code: ErrorCode,
        *,
        params: dict[str, Any] | None = None,
        fields: FieldErrors | None = None,
        details: dict[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(code)
        self.status = ERRORS[code].status
        self.code = code
        self.params = params or {}
        self.fields = fields or {}
        self.details = details or {}
        self.headers = dict(headers or {})


def field_problem(key: FieldError, **params: Any) -> dict[str, Any]:
    """One entry of a 422's `fields`, shaped as validation_error shapes pydantic's."""
    return {"key": f"errors.{key}", "params": params}


def field_error(field: str, key: FieldError, **params: Any) -> AppError:
    """A 422 for one field, for checks that need the database (so they can't live in the schema)."""
    return AppError(ErrorCode.VALIDATION_FAILED, fields={field: field_problem(key, **params)})


def invalid_field(key: FieldError, **params: Any) -> PydanticCustomError:
    """For schema validators: pydantic reports it with `key` as its type, which validation_error keeps."""
    return PydanticCustomError(key, FIELD_TEXT[key], params)


def rate_limited(retry_after_s: int) -> AppError:
    return AppError(
        ErrorCode.RATE_LIMITED,
        params={"retry_after_s": retry_after_s},
        headers={"Retry-After": str(retry_after_s)},
    )


def error_body(error: AppError, request_id: str | None) -> dict[str, Any]:
    return {
        "code": error.code,
        "message_key": f"errors.{error.code}",
        "params": error.params,
        "fields": error.fields,
        "details": error.details,
        "request_id": request_id,
    }


def error_response(request: Request, error: AppError, status: int | None = None) -> JSONResponse:
    request_id = getattr(request.state, "request_id", None)
    body = error_body(error, request_id)
    headers = {**error.headers, **({"X-Request-ID": request_id} if request_id else {})}
    return JSONResponse({"error": body}, status_code=status or error.status, headers=headers)


LOCATIONS = ("body", "query", "path", "header", "cookie")


def field_path(loc: tuple[int | str, ...]) -> str:
    """("body", "exercises", 0, "reps") → "exercises[0].reps", the path format the admin uses. An error about
    the whole body (no field) is "body", never ""."""
    parts = loc[1:] if loc and loc[0] in LOCATIONS else loc
    path = ""
    for part in parts:
        if isinstance(part, int):
            path += f"[{part}]"
        else:
            path += f".{part}" if path else part
    return path or "body"


def limit_params(ctx: dict[str, Any]) -> dict[str, int | float]:
    return {LIMIT_PARAMS[name]: plain_number(value) for name, value in ctx.items() if name in LIMIT_PARAMS}


def plain_number(value: Any) -> int | float:
    """Limits can be Decimal (height_cm), which JSON can't carry: 272 → 272, 72.5 → 72.5."""
    return int(value) if value == int(value) else float(value)


def validation_error(request: Request, exc: RequestValidationError) -> AppError:
    errors = exc.errors()
    content_type = request.headers.get("content-type", "")
    in_body = any(error["loc"][:1] == ("body",) for error in errors)  # not a file sent with a bad query
    if in_body and content_type and not content_type.startswith("application/json"):
        return AppError(ErrorCode.UNSUPPORTED_MEDIA_TYPE)
    if any(error["type"] == "json_invalid" for error in errors):
        return AppError(ErrorCode.BAD_REQUEST)
    return AppError(ErrorCode.VALIDATION_FAILED, fields=fields_of(errors))


def fields_of(errors: Sequence[Any], prefix: tuple[str, ...] = ()) -> FieldErrors:
    """Pydantic's errors as our `fields`; `prefix` puts a value's errors under its name (`limits.…`)."""
    fields: FieldErrors = {}
    for error in errors:
        kind = error["type"]
        key = (
            FieldError(kind)
            if kind in CUSTOM_FIELD_KEYS
            else PYDANTIC_FIELD_KEYS.get(kind, FieldError.FIELD_INVALID)
        )
        # Our own keys carry their params already ({min} / {max}); pydantic's get renamed.
        ctx = error.get("ctx") or {}
        params = ctx if kind in CUSTOM_FIELD_KEYS else limit_params(ctx)
        fields.setdefault(field_path((*prefix, *error["loc"])), field_problem(key, **params))
    return fields


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def on_app_error(request: Request, exc: AppError) -> JSONResponse:
        return error_response(request, exc)

    @app.exception_handler(RequestValidationError)
    async def on_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return error_response(request, validation_error(request, exc))

    @app.exception_handler(HTTPException)
    async def on_http_error(request: Request, exc: HTTPException) -> JSONResponse:
        # A status we have no code for keeps its real status (a 4xx must not turn into a 500), with the
        # nearest generic code.
        status = exc.status_code
        fallback = ErrorCode.SERVER_ERROR if status >= 500 else ErrorCode.BAD_REQUEST
        code = STATUS_CODES.get(status, fallback)
        return error_response(request, AppError(code, headers=exc.headers), status)

    async def on_outage(request: Request, exc: Exception) -> JSONResponse:
        structlog.get_logger().warning("dependency_unavailable", error_type=type(exc).__name__)
        retry = {"Retry-After": str(OUTAGE_RETRY_AFTER_S)}
        return error_response(request, AppError(ErrorCode.UNAVAILABLE, headers=retry))

    for outage in OUTAGE_ERRORS:
        app.add_exception_handler(outage, on_outage)

    @app.exception_handler(Exception)
    async def on_crash(request: Request, exc: Exception) -> JSONResponse:
        # The log gets where it failed but not the exception's message: a database error's DETAIL can hold
        # the row's values (an email, say). The body gets neither; the request id ties the two together.
        structlog.get_logger().error(
            "unhandled_error",
            error_type=type(exc).__name__,
            # file:line and function only: the source lines could quote values too.
            frames=[
                f"{frame.filename}:{frame.lineno} {frame.name}"
                for frame in traceback.extract_tb(exc.__traceback__)
            ],
        )
        # This answer is sent outside our middleware, so it adds the headers they would have added.
        headers = {**SECURITY_HEADERS, "Content-Security-Policy": CSP, "Cache-Control": "no-store"}
        return error_response(request, AppError(ErrorCode.SERVER_ERROR, headers=headers))
