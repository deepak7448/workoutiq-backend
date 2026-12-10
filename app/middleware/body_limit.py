from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.errors import AppError, error_response
from app.core.messages import ErrorCode


class ContentLengthLimitMiddleware:
    """Refuses a declared body over the limit with the one error body (413 `payload_too_large`).

    FastAPI's own `max_body_size` (set on the API router) still counts the bytes of bodies sent without a
    Content-Length, but it answers an oversized Content-Length with plain text, so this answers first.
    """

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and self.declared_length(scope) > self.max_bytes:
            response = error_response(Request(scope), AppError(ErrorCode.PAYLOAD_TOO_LARGE))
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)

    @staticmethod
    def declared_length(scope: Scope) -> int:
        value = Headers(scope=scope).get("content-length", "")
        return int(value) if value.isdigit() else 0
