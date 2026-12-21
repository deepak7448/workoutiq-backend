import re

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

    def __init__(self, app: ASGIApp, max_bytes: int, route_limits: dict[str, int]) -> None:
        self.app = app
        self.max_bytes = max_bytes
        # Routes that allow other sizes (the workout sync, images): a pattern for "METHOD path" → the limit.
        self.route_limits = route_limits

    def limit_for(self, route: str) -> int:
        for pattern, limit in self.route_limits.items():
            if re.fullmatch(pattern, route):
                return limit
        return self.max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            limit = self.limit_for(f"{scope['method']} {scope['path']}")
            if self.declared_length(scope) > limit:
                response = error_response(Request(scope), AppError(ErrorCode.PAYLOAD_TOO_LARGE))
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)

    @staticmethod
    def declared_length(scope: Scope) -> int:
        value = Headers(scope=scope).get("content-length", "")
        # ASCII digits only: str.isdigit() also accepts "²", which int() refuses (a 500).
        return int(value) if re.fullmatch(r"[0-9]+", value) else 0
