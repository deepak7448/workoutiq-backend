import uuid

import structlog
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send


def valid_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


class RequestIdMiddleware:
    """Takes `X-Request-ID` if it is a UUID, else makes one; binds it to logs and echoes it back."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        incoming = Headers(scope=scope).get("X-Request-ID", "")
        request_id = incoming if valid_uuid(incoming) else str(uuid.uuid4())
        # request.state reads scope["state"]; the error handlers put the id in error bodies from there.
        scope.setdefault("state", {})["request_id"] = request_id
        # Each request runs in its own task, so this binding can't leak into another request. It stays bound
        # after an exception, so the crash log line still carries the id.
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        await self.app(scope, receive, send_with_id)
