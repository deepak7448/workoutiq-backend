"""Shared dependencies: db session, services, the signed-in caller, permissions and rate limits."""

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Query, Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.email import EmailClient
from app.core.config import Settings
from app.core.errors import AppError
from app.core.messages import ErrorCode
from app.core.pagination import CATALOGUE_MAX_LIMIT, DEFAULT_LIMIT, PageRequest, decode_cursor
from app.core.permissions import can
from app.core.security import same_secret
from app.services import rate_limit as limits
from app.services.auth import AuthService, Caller
from app.services.catalogue import CatalogueService
from app.services.meta import MetaService
from app.services.users import UsersService

# `__Host-`: the browser only accepts them Secure, on path /, with no Domain, so no subdomain can plant one.
ACCESS_COOKIE = "__Host-wiq_at"
CSRF_COOKIE = "__Host-wiq_csrf"
# Path /api/v1/auth keeps it off every other request, and a path rules out the `__Host-` prefix.
REFRESH_COOKIE = "wiq_rt"
CSRF_HEADER = "X-CSRF-Token"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def app_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    """One session per request. Services commit; anything not committed is rolled back on close."""
    async with request.app.state.sessionmaker() as session:
        yield session


def get_redis(request: Request) -> Redis:
    redis: Redis = request.app.state.redis
    return redis


def get_email(request: Request) -> EmailClient:
    email: EmailClient = request.app.state.email
    return email


def client_ip(request: Request) -> str:
    # Behind the load balancer, uvicorn's --proxy-headers puts the real client address here.
    return request.client.host if request.client else "unknown"


AppSettings = Annotated[Settings, Depends(app_settings)]
Db = Annotated[AsyncSession, Depends(get_db)]
RedisDep = Annotated[Redis, Depends(get_redis)]
ClientIp = Annotated[str, Depends(client_ip)]


def get_auth_service(
    db: Db, redis: RedisDep, email: Annotated[EmailClient, Depends(get_email)], settings: AppSettings
) -> AuthService:
    return AuthService(db, redis, email, settings)


def get_users_service(db: Db) -> UsersService:
    return UsersService(db)


def get_meta_service(db: Db, request: Request) -> MetaService:
    return MetaService(db, request.app.state.app_config_defaults)


def get_catalogue_service(db: Db, redis: RedisDep) -> CatalogueService:
    return CatalogueService(db, redis)


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]
CatalogueServiceDep = Annotated[CatalogueService, Depends(get_catalogue_service)]
UsersServiceDep = Annotated[UsersService, Depends(get_users_service)]
MetaServiceDep = Annotated[MetaService, Depends(get_meta_service)]


def session_token(request: Request) -> str:
    """Phone: `Authorization: Bearer`. Admin: the access cookie, plus the CSRF header on writes."""
    scheme, _, bearer = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() == "bearer" and bearer:
        return bearer
    cookie = request.cookies.get(ACCESS_COOKIE)
    if not cookie:
        raise AppError(ErrorCode.UNAUTHENTICATED)
    check_csrf(request)
    return cookie


SessionToken = Annotated[str, Depends(session_token)]


async def current_user(request: Request, token: SessionToken, auth: AuthServiceDep) -> Caller:
    caller = await auth.authenticate(token)
    request.state.user_id = str(caller.user.id)  # for the access log (hashed there)
    return caller


def check_csrf(request: Request) -> None:
    """Double-submit: a write must echo the readable CSRF cookie in a header (ARCHITECTURE §6.3)."""
    if request.method in SAFE_METHODS:
        return
    expected = request.cookies.get(CSRF_COOKIE)
    if not expected or not same_secret(request.headers.get(CSRF_HEADER, ""), expected):
        raise AppError(ErrorCode.CSRF_FAILED)


CurrentUser = Annotated[Caller, Depends(current_user)]


async def optional_user(request: Request, auth: AuthServiceDep) -> Caller | None:
    """For public routes with a signed-in extra (a premium program's body): None without credentials, the
    caller with valid ones, and the usual 401 with bad ones."""
    if "Authorization" not in request.headers and ACCESS_COOKIE not in request.cookies:
        return None
    return await current_user(request, session_token(request), auth)


OptionalUser = Annotated[Caller | None, Depends(optional_user)]


def page_request(
    limit: Annotated[int, Query(ge=1, le=CATALOGUE_MAX_LIMIT)] = DEFAULT_LIMIT, cursor: str | None = None
) -> PageRequest:
    return PageRequest(limit=limit, offset=decode_cursor(cursor) if cursor else 0)


Page = Annotated[PageRequest, Depends(page_request)]


def require_perm(area: str, action: str) -> Callable[..., Awaitable[Caller]]:
    """Every admin route declares one, e.g. `Depends(require_perm("exercises", "publish"))`."""

    async def check(caller: CurrentUser, request: Request) -> Caller:
        if not can(request.app.state.rbac, caller.role, area, action):
            raise AppError(ErrorCode.FORBIDDEN)
        return caller

    check.permission = (area, action)  # type: ignore[attr-defined]  # read by the route-walk test
    return check


def rate_limit(bucket: str, limit: int, window_s: int) -> Callable[..., Awaitable[None]]:
    """Per signed-in user when `current_user` ran first, else per client IP (ARCHITECTURE §9)."""

    async def check(request: Request, redis: RedisDep, ip: ClientIp) -> None:
        who = getattr(request.state, "user_id", None) or ip
        await limits.enforce(redis, f"{bucket}:{who}", limit, window_s)

    return check
