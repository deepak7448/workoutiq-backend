import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

import structlog
from alembic.script import ScriptDirectory
from arq.connections import ArqRedis
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.v1 import MAX_JSON_BODY_BYTES, api_router, workouts
from app.clients.ai import ai_client
from app.clients.app_store import app_store_client
from app.clients.email import QueuedEmailClient
from app.clients.google_id import google_sign_in_client
from app.clients.play_billing import play_billing_client
from app.clients.storage import s3_storage
from app.core.config import Settings, get_settings
from app.core.errors import install_error_handlers
from app.core.logging import configure_logging
from app.core.permissions import parse_matrix
from app.core.seed_files import read_seed_json
from app.db.session import create_engine
from app.middleware.access_log import AccessLogMiddleware
from app.middleware.body_limit import ContentLengthLimitMiddleware
from app.middleware.request_id import RequestIdMiddleware
from app.middleware.security_headers import SecurityHeadersMiddleware
from app.middleware.trusted_host import HostCheckMiddleware
from app.schemas.notifications import NotificationPrefs
from app.services.coach.guard import CoachRules
from app.services.meta import ConfigCache, ensure_config_defaults, require_grievance_contact
from app.services.otp import CODE_TTL
from app.services.progress import ProgressRules

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "alembic"
# A readiness probe must answer quickly even when a dependency hangs.
CHECK_TIMEOUT_S = 2


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    # The head can't change while the process runs, so read it once.
    migrations_head = ScriptDirectory(str(MIGRATIONS_DIR)).get_current_head()
    admin_demo = read_seed_json(settings.seed_data_dir, "admin_demo.json")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.engine = create_engine(settings.database_url)
        app.state.sessionmaker = async_sessionmaker(app.state.engine, expire_on_commit=False)
        # One Redis client for rate limits and the job queue (ArqRedis is a redis.asyncio.Redis).
        app.state.redis = ArqRedis.from_url(settings.redis_url)
        app.state.email = QueuedEmailClient(app.state.redis, expires=CODE_TTL)
        # Catalogue responses live in their own Redis DB (an LRU cache in production), away from auth keys.
        app.state.cache = Redis.from_url(settings.cache_redis_url)
        try:
            async with app.state.engine.begin() as conn:
                await ensure_config_defaults(conn)
        except (OSError, SQLAlchemyError) as exc:
            # Still serves: a missing row reads as its default, and the next start or `make seed` adds it.
            structlog.get_logger().warning("configuration_defaults_not_seeded", error_type=type(exc).__name__)
        if settings.env == "prod":
            # Like a placeholder secret, but the value lives in the configuration table (DECISIONS D-11).
            async with app.state.sessionmaker() as session:
                await require_grievance_contact(session, app.state.configuration)
        async with AsyncExitStack() as resources:
            # Private photos (presigned links only; nothing is uploaded through the API).
            app.state.storage = await resources.enter_async_context(s3_storage(settings))
            app.state.google_id = await resources.enter_async_context(google_sign_in_client(settings))
            # The stores' servers (DECISIONS D-4); None where a store isn't set up.
            app.state.play_billing = await resources.enter_async_context(play_billing_client(settings))
            app.state.app_store = await resources.enter_async_context(app_store_client(settings))
            if settings.jobs_mode == "inline":
                # Imported only here: importing app.worker.main sets up a worker process (its error tracker).
                from app.worker.inline import jobs_in_process

                await resources.enter_async_context(jobs_in_process(settings))
            structlog.get_logger().info("app_started", env=settings.env)
            yield
        await app.state.redis.aclose()
        await app.state.cache.aclose()
        await app.state.engine.dispose()

    # The API description and /docs exist only on a developer's machine.
    in_dev = settings.env == "dev"
    app = FastAPI(
        title="workoutIQ API",
        lifespan=lifespan,
        docs_url="/docs" if in_dev else None,
        redoc_url=None,
        openapi_url="/openapi.json" if in_dev else None,
    )
    app.state.settings = settings
    app.state.rbac = parse_matrix(admin_demo)
    app.state.configuration = ConfigCache(live=settings.env == "prod")
    app.state.progress_rules = ProgressRules.from_json(
        read_seed_json(settings.seed_data_dir, "progress.json")
    )
    app.state.coach_rules = CoachRules.from_seed(settings.seed_data_dir)
    app.state.notification_defaults = NotificationPrefs.new_user(
        read_seed_json(settings.seed_data_dir, "copy_profile.json")
    )
    app.state.ai = ai_client(settings)  # None: the coach answers 503 coach_disabled
    install_error_handlers(app)
    # The last one added runs first. Outermost first: request id, security headers, trusted host, CORS, access
    # log, body limit (ARCHITECTURE §5).
    app.add_middleware(
        ContentLengthLimitMiddleware,
        max_bytes=MAX_JSON_BODY_BYTES,
        prefix_limits={workouts.SYNC_PREFIX: workouts.SYNC_MAX_BODY_BYTES},
    )
    app.add_middleware(AccessLogMiddleware, log_hash_salt=settings.log_hash_salt)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.admin_origin],
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=[
            "Content-Type",
            "X-CSRF-Token",
            "Idempotency-Key",
            "X-Request-ID",
            "X-App-Version",
            "If-None-Match",
        ],
        expose_headers=["X-Request-ID", "Retry-After", "ETag"],
    )
    app.add_middleware(HostCheckMiddleware, allowed_hosts=settings.allowed_hosts)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(RequestIdMiddleware)
    app.include_router(api_router)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> JSONResponse:
        """The load balancer's health check: 503 only when the database or Redis is out of reach. The
        migration state is reported but doesn't fail it: during a deploy (and after a rollback) the old
        tasks run against a newer schema on purpose (expand → migrate → contract) and must keep serving.
        The smoke test checks it, and the logged line feeds the "migrations differ" alarm."""
        db, migrations = await check_db(app, migrations_head)
        redis = await check_redis(app)
        if db == "ok" and migrations != "ok":
            structlog.get_logger().warning("migrations_not_at_head")
        ready = db == "ok" and redis == "ok"
        return JSONResponse(
            {"status": "ok" if ready else "fail", "db": db, "redis": redis, "migrations": migrations},
            status_code=200 if ready else 503,
        )

    return app


async def check_db(app: FastAPI, migrations_head: str | None) -> tuple[str, str]:
    """Returns (db, migrations) as "ok" / "fail"."""
    try:
        async with asyncio.timeout(CHECK_TIMEOUT_S), app.state.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
            try:
                version = await conn.scalar(text("SELECT version_num FROM alembic_version"))
            except Exception:  # no alembic_version table yet
                return "ok", "fail"
    # Any failure means "not ready"; the probe body never carries details (ARCHITECTURE §13).
    except Exception:
        return "fail", "fail"
    return "ok", "ok" if version == migrations_head else "fail"


async def check_redis(app: FastAPI) -> str:
    try:
        async with asyncio.timeout(CHECK_TIMEOUT_S):
            await app.state.redis.ping()
    except Exception:
        return "fail"
    return "ok"
