import time

import structlog
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import hash_for_logs

log = structlog.get_logger()
MAX_APP_VERSION_CHARS = 32


class AccessLogMiddleware:
    """One line per request: method, route template, status, duration, hashed user, app version.
    Never bodies, tokens, query strings or raw paths (a path can hold an id)."""

    def __init__(self, app: ASGIApp, log_hash_salt: str) -> None:
        self.app = app
        self.salt = log_hash_salt

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        status = 500  # stays 500 if the app raises before answering

        async def send_with_status(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_with_status)
        finally:
            user_id = scope.get("state", {}).get("user_id")
            log.info(
                "request",
                method=scope["method"],
                route=getattr(scope.get("route"), "path", "unmatched"),
                status=status,
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
                user=hash_for_logs(user_id, self.salt) if user_id else None,
                app_version=Headers(scope=scope).get("X-App-Version", "")[:MAX_APP_VERSION_CHARS] or None,
            )
