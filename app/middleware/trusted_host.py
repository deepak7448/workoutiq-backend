from collections.abc import Sequence

from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

# The load balancer's health check sends the target's private IP as Host; these show nothing private.
HEALTH_PATHS = frozenset({"/healthz", "/readyz"})


class HostCheckMiddleware:
    """Starlette's TrustedHostMiddleware (a wrong Host gets its plain 400), except on the health checks."""

    def __init__(self, app: ASGIApp, allowed_hosts: Sequence[str]) -> None:
        self.app = app
        self.checked = TrustedHostMiddleware(app, allowed_hosts=allowed_hosts, www_redirect=False)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] in HEALTH_PATHS:
            await self.app(scope, receive, send)
            return
        await self.checked(scope, receive, send)
