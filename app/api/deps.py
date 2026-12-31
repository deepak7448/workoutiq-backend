"""Shared dependencies: db session, services, the signed-in caller, permissions and rate limits."""

import uuid
from collections.abc import AsyncIterable, AsyncIterator, Awaitable, Callable
from typing import Annotated, Any, get_args

from arq.connections import ArqRedis
from fastapi import Depends, Header, Path, Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import ClientDisconnect

from app.api.idempotency import IDEMPOTENCY_KEY_PATTERN
from app.clients.email import EmailClient
from app.clients.storage import Storage
from app.core.config import Settings
from app.core.errors import AppError, rate_limited
from app.core.messages import ErrorCode
from app.core.pagination import CatalogueParams
from app.core.permissions import can
from app.core.security import same_secret
from app.schemas.catalogue import KEY_MAX_LENGTH, KEY_PATTERN, REF_PATTERN
from app.schemas.routines import CLIENT_ID_PATTERN
from app.schemas.uploads import ImageType
from app.services import rate_limit as limits
from app.services.account_deletion import AccountDeletionService
from app.services.activity import ActivityService
from app.services.admin.content import AdminContentService
from app.services.admin.exercise_csv import ExerciseCsvService
from app.services.admin.media import AdminMediaService
from app.services.admin.overview import AdminOverviewService
from app.services.admin.people import AdminPeopleService
from app.services.admin.top_bar import AdminTopBarService
from app.services.auth import AuthService, Caller
from app.services.catalogue import CatalogueService
from app.services.coach.service import CoachService
from app.services.export import ExportService
from app.services.google_sign_in import GoogleSignInService
from app.services.heart_rate import HeartRateService
from app.services.imports import ImportsService
from app.services.measurements import MeasurementsService
from app.services.meta import MetaService
from app.services.notifications import NotificationsService
from app.services.nutrition import NutritionService
from app.services.own_exercises import OwnExercisesService
from app.services.progress import ProgressService
from app.services.recovery import RecoveryService
from app.services.routines import RoutinesService
from app.services.subscriptions import SubscriptionsService
from app.services.uploads import UploadsService
from app.services.users import UsersService
from app.services.workouts import WorkoutsService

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


def get_queue(request: Request) -> ArqRedis:
    # The same client as get_redis: an ArqRedis is a Redis client that also queues jobs.
    queue: ArqRedis = request.app.state.redis
    return queue


def get_email(request: Request) -> EmailClient:
    email: EmailClient = request.app.state.email
    return email


def get_storage(request: Request) -> Storage:
    storage: Storage = request.app.state.storage
    return storage


def client_ip(request: Request) -> str:
    # Behind the load balancer, uvicorn's --proxy-headers puts the real client address here.
    return request.client.host if request.client else "unknown"


AppSettings = Annotated[Settings, Depends(app_settings)]
Db = Annotated[AsyncSession, Depends(get_db)]
RedisDep = Annotated[Redis, Depends(get_redis)]
QueueDep = Annotated[ArqRedis, Depends(get_queue)]
StorageDep = Annotated[Storage, Depends(get_storage)]
ClientIp = Annotated[str, Depends(client_ip)]


def get_meta_service(db: Db, request: Request) -> MetaService:
    return MetaService(db, request.app.state.configuration)


MetaServiceDep = Annotated[MetaService, Depends(get_meta_service)]


def get_auth_service(
    db: Db,
    redis: RedisDep,
    email: Annotated[EmailClient, Depends(get_email)],
    settings: AppSettings,
    meta: MetaServiceDep,
    storage: StorageDep,
) -> AuthService:
    return AuthService(db, redis, email, settings, meta, storage)


def get_users_service(db: Db, storage: StorageDep, meta: MetaServiceDep) -> UsersService:
    return UsersService(db, storage, meta)


def get_catalogue_service(
    db: Db, request: Request, meta: MetaServiceDep, storage: StorageDep
) -> CatalogueService:
    return CatalogueService(db, request.app.state.cache, meta, storage)


def get_workouts_service(db: Db, request: Request, meta: MetaServiceDep) -> WorkoutsService:
    # app.state.redis is an ArqRedis: the job queue too.
    return WorkoutsService(db, request.app.state.redis, meta)


def get_heart_rate_service(db: Db, redis: RedisDep, meta: MetaServiceDep) -> HeartRateService:
    return HeartRateService(db, redis, meta)


def get_imports_service(db: Db, redis: RedisDep, meta: MetaServiceDep) -> ImportsService:
    return ImportsService(db, redis, meta)


def get_activity_service(db: Db, redis: RedisDep, meta: MetaServiceDep) -> ActivityService:
    return ActivityService(db, redis, meta)


def get_routines_service(db: Db, meta: MetaServiceDep) -> RoutinesService:
    return RoutinesService(db, meta)


def get_own_exercises_service(db: Db, queue: QueueDep, meta: MetaServiceDep) -> OwnExercisesService:
    return OwnExercisesService(db, queue, meta)


def get_nutrition_service(db: Db, redis: RedisDep, meta: MetaServiceDep) -> NutritionService:
    return NutritionService(db, redis, meta)


def get_measurements_service(db: Db) -> MeasurementsService:
    return MeasurementsService(db)


def get_notifications_service(db: Db, request: Request) -> NotificationsService:
    return NotificationsService(db, request.app.state.notification_defaults)


def get_uploads_service(
    db: Db, storage: StorageDep, request: Request, meta: MetaServiceDep
) -> UploadsService:
    # app.state.redis is an ArqRedis: the job queue too.
    return UploadsService(db, storage, request.app.state.redis, meta)


def get_progress_service(db: Db, request: Request, meta: MetaServiceDep) -> ProgressService:
    return ProgressService(db, request.app.state.progress_rules, meta)


def get_recovery_service(db: Db, request: Request) -> RecoveryService:
    return RecoveryService(db, request.app.state.progress_rules)


def get_coach_service(db: Db, redis: RedisDep, request: Request, meta: MetaServiceDep) -> CoachService:
    return CoachService(db, redis, request.app.state.ai, request.app.state.coach_rules, meta)


def get_subscriptions_service(db: Db, request: Request, meta: MetaServiceDep) -> SubscriptionsService:
    # The store clients are None where that store isn't set up (503 `store_unavailable`).
    return SubscriptionsService(db, meta, request.app.state.play_billing, request.app.state.app_store)


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


def get_export_service(db: Db, storage: StorageDep, request: Request, meta: MetaServiceDep) -> ExportService:
    # app.state.redis is an ArqRedis: the job queue too.
    return ExportService(db, storage, request.app.state.redis, meta)


def get_google_sign_in_service(db: Db, auth: AuthServiceDep, request: Request) -> GoogleSignInService:
    return GoogleSignInService(db, auth, request.app.state.google_id)  # None where it isn't set up (503)


GoogleSignInServiceDep = Annotated[GoogleSignInService, Depends(get_google_sign_in_service)]


def get_account_deletion_service(
    db: Db, auth: AuthServiceDep, google: GoogleSignInServiceDep, request: Request
) -> AccountDeletionService:
    return AccountDeletionService(db, auth, google, request.app.state.redis)


ExportServiceDep = Annotated[ExportService, Depends(get_export_service)]
AccountDeletionServiceDep = Annotated[AccountDeletionService, Depends(get_account_deletion_service)]


def get_admin_overview_service(db: Db, meta: MetaServiceDep) -> AdminOverviewService:
    return AdminOverviewService(db, meta)


def get_admin_people_service(
    db: Db, meta: MetaServiceDep, auth: AuthServiceDep, request: Request
) -> AdminPeopleService:
    # app.state.redis is an ArqRedis: the job queue too.
    return AdminPeopleService(db, meta, auth, request.app.state.redis, request.app.state.rbac)


def get_admin_content_service(db: Db) -> AdminContentService:
    return AdminContentService(db)


AdminContentServiceDep = Annotated[AdminContentService, Depends(get_admin_content_service)]


def get_exercise_csv_service(content: AdminContentServiceDep, redis: RedisDep) -> ExerciseCsvService:
    return ExerciseCsvService(content, redis)


def get_admin_top_bar_service(db: Db, request: Request) -> AdminTopBarService:
    return AdminTopBarService(db, request.app.state.rbac)


ExerciseCsvServiceDep = Annotated[ExerciseCsvService, Depends(get_exercise_csv_service)]
AdminTopBarServiceDep = Annotated[AdminTopBarService, Depends(get_admin_top_bar_service)]
AdminOverviewServiceDep = Annotated[AdminOverviewService, Depends(get_admin_overview_service)]
AdminPeopleServiceDep = Annotated[AdminPeopleService, Depends(get_admin_people_service)]
CatalogueServiceDep = Annotated[CatalogueService, Depends(get_catalogue_service)]
UsersServiceDep = Annotated[UsersService, Depends(get_users_service)]
WorkoutsServiceDep = Annotated[WorkoutsService, Depends(get_workouts_service)]
HeartRateServiceDep = Annotated[HeartRateService, Depends(get_heart_rate_service)]
ImportsServiceDep = Annotated[ImportsService, Depends(get_imports_service)]
ActivityServiceDep = Annotated[ActivityService, Depends(get_activity_service)]
RoutinesServiceDep = Annotated[RoutinesService, Depends(get_routines_service)]
OwnExercisesServiceDep = Annotated[OwnExercisesService, Depends(get_own_exercises_service)]
NutritionServiceDep = Annotated[NutritionService, Depends(get_nutrition_service)]
MeasurementsServiceDep = Annotated[MeasurementsService, Depends(get_measurements_service)]
UploadsServiceDep = Annotated[UploadsService, Depends(get_uploads_service)]
ProgressServiceDep = Annotated[ProgressService, Depends(get_progress_service)]
RecoveryServiceDep = Annotated[RecoveryService, Depends(get_recovery_service)]
CoachServiceDep = Annotated[CoachService, Depends(get_coach_service)]
NotificationsServiceDep = Annotated[NotificationsService, Depends(get_notifications_service)]
SubscriptionsServiceDep = Annotated[SubscriptionsService, Depends(get_subscriptions_service)]


def get_admin_media_service(
    uploads: UploadsServiceDep, settings: AppSettings, request: Request
) -> AdminMediaService:
    return AdminMediaService(uploads, request.app.state.rbac, videos_on=settings.video_uploads_on)


AdminMediaServiceDep = Annotated[AdminMediaService, Depends(get_admin_media_service)]


async def received(request: Request) -> AsyncIterator[bytes]:
    try:
        async for chunk in request.stream():
            yield chunk
    except ClientDisconnect:  # nobody reads the answer; without this it is logged as a crash
        raise AppError(ErrorCode.UPLOAD_FAILED) from None


def file_body(request: Request) -> AsyncIterable[bytes]:
    """The raw request body, read by the service while it counts the bytes."""
    return received(request)


FileBody = Annotated[AsyncIterable[bytes], Depends(file_body)]
# How the API description shows it. The declared type is ignored: only the bytes decide.
IMAGE_BODY: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {name: {"schema": {"type": "string", "format": "binary"}} for name in get_args(ImageType)},
    }
}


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


# `?limit=&cursor=` on catalogue lists; the cursor is checked when the params are built.
Page = Annotated[CatalogueParams, Depends()]
# A catalogue id in the path (`/exercises/{exercise_id}`): the same rule as in the filters.
PathKey = Annotated[str, Path(max_length=KEY_MAX_LENGTH, pattern=KEY_PATTERN)]
# The same, or `custom:<uuid>` for one of the person's own (API.md §7a).
PathRef = Annotated[str, Path(max_length=KEY_MAX_LENGTH, pattern=REF_PATTERN)]
# The phone's own id of a routine or food log entry.
ClientId = Annotated[str, Path(pattern=CLIENT_ID_PATTERN)]
# Required on the POSTs marked IK in API.md (ARCHITECTURE §8).
IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", pattern=IDEMPOTENCY_KEY_PATTERN)]


def require_perm(area: str, action: str) -> Callable[..., Awaitable[Caller]]:
    """Every admin route declares one, e.g. `Depends(require_perm("exercises", "publish"))`. Staff
    permissions hold only in a sign-in made on the admin site (user decision 2026-12-10): on the phone,
    staff are users."""

    async def check(caller: CurrentUser, request: Request) -> Caller:
        if caller.client != "admin" or not can(request.app.state.rbac, caller.role, area, action):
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


# ARCHITECTURE §9: sync writes (workouts, heart rate, imports, activity, the data deletions), 120 / min per
# user, so a long offline backlog fits.
sync_limit = Depends(rate_limit("sync", 120, 60))
# ARCHITECTURE §9: admin, 120 / min per staff member. List it after the route's require_perm, so it counts per
# person.
admin_limit = Depends(rate_limit("admin", 120, 60))


def admin_access(area: str, action: str) -> list[Any]:
    """An admin route's dependencies: its permission, then the admin rate limit (counted per person)."""
    return [Depends(require_perm(area, action)), admin_limit]


# ARCHITECTURE §9: other reads, 300 / min per user.
personal_reads = Depends(rate_limit("reads", 300, 60))
# Purchase checks: 30 / hour per user, a bound on calls to the stores' APIs. Verify counts one; restore counts
# one per purchase it sends (count_purchase_checks).
PURCHASE_CHECKS_PER_HOUR = 30
purchase_limit = Depends(rate_limit("purchases", PURCHASE_CHECKS_PER_HOUR, 3600))


async def count_purchase_checks(redis: Redis, user_id: uuid.UUID, checks: int) -> None:
    await limits.enforce(redis, f"purchases:{user_id}", PURCHASE_CHECKS_PER_HOUR, 3600, cost=checks)


# Store webhooks: only refused (401) calls count, 60 / min per IP (best effort, ARCHITECTURE §9).
REFUSED_WEBHOOKS_PER_MIN = 60


def refused_webhooks_key(ip: str) -> str:
    return f"webhooks_refused:{ip}"


async def count_refused_webhooks(redis: RedisDep, ip: ClientIp) -> AsyncIterator[None]:
    """The store's proof is checked first; a refused call over the limit gets 429 instead of 401. Google's
    pushes come from Google's shared addresses, which anyone's Pub/Sub subscription can use, so a genuine
    push is never refused here."""
    try:
        yield
    except AppError as error:
        if error.code == ErrorCode.UNAUTHENTICATED:
            wait_s = await limits.retry_after(redis, refused_webhooks_key(ip), REFUSED_WEBHOOKS_PER_MIN, 60)
            if wait_s:
                raise rate_limited(wait_s) from None
        raise


async def refused_webhooks_gate(redis: RedisDep, ip: ClientIp) -> None:
    """Apple's hook: an address past the limit gets 429 before its signature chain is checked (Apple sends
    from its own addresses)."""
    wait_s = await limits.wait_needed(redis, refused_webhooks_key(ip), REFUSED_WEBHOOKS_PER_MIN, 60)
    if wait_s:
        raise rate_limited(wait_s)


webhook_refusals = Depends(count_refused_webhooks)
webhook_gate = Depends(refused_webhooks_gate)


def require_cron_secret(settings: AppSettings, x_cron_secret: Annotated[str | None, Header()] = None) -> None:
    """The outside scheduler's key (JOBS_MODE=inline). Elsewhere the route answers as if it didn't exist."""
    if settings.jobs_mode != "inline" or settings.cron_secret is None:
        raise AppError(ErrorCode.NOT_FOUND)
    if not same_secret(x_cron_secret or "", settings.cron_secret.get_secret_value()):
        raise AppError(ErrorCode.UNAUTHENTICATED)
