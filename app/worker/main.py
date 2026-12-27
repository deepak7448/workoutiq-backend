"""arq workers (ARCHITECTURE §10), one process each:
- `uv run arq app.worker.main.WorkerSettings`: the default queue (progress rebuilds, photo and image
  checks, data exports, account purges), the hourly `reconcile_subscriptions` and the nightly
  `purge_expired`;
- `uv run arq app.worker.main.EmailWorkerSettings`: emails on their own queue, so a code never waits behind a
  backlog of other jobs;
- `uv run arq app.worker.main.VideoWorkerSettings`: video checks on their own queue, one at a time, so an
  encode never holds up the other jobs.
With JOBS_MODE=inline the API runs these same workers in its own process instead (app/worker/inline.py).
"""

import logging
from contextlib import AsyncExitStack
from dataclasses import replace
from typing import Any, ClassVar

import httpx
import structlog
from arq.connections import RedisSettings
from arq.cron import cron
from arq.worker import Retry, func
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.clients.app_store import app_store_client
from app.clients.email import (
    EMAIL_QUEUE,
    TEMPORARY_FAILURES,
    EmailMessage,
    EmailRejected,
    Template,
    email_client,
)
from app.clients.play_billing import play_billing_client
from app.clients.storage import s3_storage
from app.core.config import REDIS_TIMEOUT_S, Settings, get_settings
from app.core.logging import configure_logging
from app.core.permissions import parse_matrix
from app.core.seed_files import read_seed_json
from app.db.session import JOB_STATEMENT_TIMEOUT_S, create_engine
from app.services.meta import ConfigCache
from app.services.progress import ProgressRules
from app.services.uploads import VIDEO_QUEUE
from app.services.video import ENCODE_TIMEOUT_S, PROBE_TIMEOUT_S
from app.worker.jobs.export import build_data_export
from app.worker.jobs.progress import refresh_progress_records
from app.worker.jobs.purge import purge_account, purge_expired
from app.worker.jobs.queues import report_queue_depth
from app.worker.jobs.subscriptions import reconcile_subscriptions
from app.worker.jobs.uploads import process_upload

log = structlog.get_logger()


# A failed send is tried again after 30 s, then 60 s (3 tries in all); the job still expires with the code.
EMAIL_MAX_TRIES = 3
RETRY_DELAY_S = 30


class EmailSendFailed(Exception):
    """Raised in place of the server's error, whose message can hold the address: arq logs the job's
    exception."""


async def send_email(ctx: dict[str, Any], to: str, template: Template, params: dict[str, str]) -> None:
    try:
        await ctx["email"].send(EmailMessage(to=to, template=template, params=params))
    except EmailRejected as exc:
        # A permanent refusal (5xx) would only be refused again, so it isn't retried.
        log.warning("email_rejected", template=template, smtp_code=exc.code)
        raise EmailSendFailed(f"rejected {exc.code}") from None
    except TEMPORARY_FAILURES as exc:
        job_try = ctx["job_try"]
        log.warning("email_failed", template=template, error_type=type(exc).__name__, job_try=job_try)
        raise Retry(defer=RETRY_DELAY_S * job_try) from None
    except Exception as exc:
        # A bug (template, bad header) fails the same way every time: no retry.
        log.error("email_failed", template=template, error_type=type(exc).__name__, job_try=ctx["job_try"])
        raise EmailSendFailed(type(exc).__name__) from None
    log.info("email_sent", template=template)


def settings_of(ctx: dict[str, Any]) -> Settings:
    """The API passes its own settings when it runs the workers itself (JOBS_MODE=inline, inline.py)."""
    settings: Settings = ctx.get("settings") or get_settings()
    return settings


def start_logging(settings: Settings) -> None:
    configure_logging(settings.log_level)
    # arq logs every job's arguments at INFO, and send_email's are an address and a code.
    logging.getLogger("arq").setLevel(logging.WARNING)


async def email_startup(ctx: dict[str, Any]) -> None:
    """The email worker needs no database: only the email client."""
    settings = settings_of(ctx)
    start_logging(settings)
    ctx["email"] = email_client(settings)


async def startup(ctx: dict[str, Any]) -> None:
    settings = settings_of(ctx)
    start_logging(settings)
    ctx["engine"] = create_engine(settings, statement_timeout_s=JOB_STATEMENT_TIMEOUT_S)
    ctx["sessionmaker"] = async_sessionmaker(ctx["engine"], expire_on_commit=False)
    # The record rules come from seed_data/progress.json, like the seed.
    rules = ProgressRules.from_json(read_seed_json(settings.seed_data_dir, "progress.json"))
    ctx["valid_reps"] = rules.valid_reps
    ctx["resources"] = AsyncExitStack()
    ctx["storage"] = await ctx["resources"].enter_async_context(s3_storage(settings))
    ctx["play_billing"] = await ctx["resources"].enter_async_context(play_billing_client(settings))
    ctx["app_store"] = await ctx["resources"].enter_async_context(app_store_client(settings))
    # The upload check reads `image_sizes` like the API reads its settings (once a minute at most).
    ctx["configuration"] = ConfigCache(live=settings.env == "prod")
    # Staff uploads are kept only while the uploader still has the permission (the API's matrix, same file).
    ctx["rbac"] = parse_matrix(read_seed_json(settings.seed_data_dir, "admin_demo.json"))
    ctx["upload_time_limit_s"] = UPLOAD_JOB_TIMEOUT_S - CHECK_MARGIN_S
    ctx["export_time_limit_s"] = EXPORT_JOB_TIMEOUT_S - CHECK_MARGIN_S


async def video_startup(ctx: dict[str, Any]) -> None:
    await startup(ctx)
    ctx["upload_time_limit_s"] = VIDEO_JOB_TIMEOUT_S - CHECK_MARGIN_S
    url = settings_of(ctx).video_encoder_url
    if url:
        # Staging and prod: ffmpeg runs in the encoder's container (no network, no secrets).
        encoder = httpx.AsyncClient(base_url=url, timeout=VIDEO_JOB_TIMEOUT_S)
        ctx["video_encoder"] = await ctx["resources"].enter_async_context(encoder)


async def shutdown(ctx: dict[str, Any]) -> None:
    await ctx["resources"].aclose()
    await ctx["engine"].dispose()


# arq reads only a settings class's own attributes (`__dict__`), not inherited ones, so each class spells out
# everything; a subclass would silently fall back to arq's defaults (Redis on localhost, DB 0).
RECONCILE_TIMEOUT_S = 600
# Batches commit one by one, so a run cut short by its timeout loses nothing: the next night goes on.
PURGE_TIMEOUT_S = 1800
UPLOAD_JOB_TIMEOUT_S = 300  # arq's default, spelled out: the upload check's limit is taken from it
# A video check probes and re-encodes (each with its own time limit, services/video.py), plus a minute to
# read the upload and store the result; arq's default 300 s would cut it.
VIDEO_JOB_TIMEOUT_S = PROBE_TIMEOUT_S + ENCODE_TIMEOUT_S + 60
# An export reads every row and photo of the person (up to `uploads.max_photos_total` photos) and writes the
# zip: minutes for the largest account.
EXPORT_JOB_TIMEOUT_S = 900
# An upload check or export stops itself this long before arq's job timeout, leaving time to mark it rejected
# or failed (a job arq times out would leave it pending or running; a cancel is kept for the worker stopping,
# which arq re-runs).
CHECK_MARGIN_S = 20
# The video worker's container gets ECS' longest stop grace period (stopTimeout 120 s, infra/): on SIGTERM
# (a deploy) arq lets a running encode finish for up to 110 s before it cancels it; a cancelled check is run
# again after the restart (the upload is still pending).
VIDEO_STOP_GRACE_S = 120


def redis_settings(settings: Settings) -> RedisSettings:
    """The API's connect timeout. arq 0.28 has no read timeout or health check setting (the inline workers,
    used live, get them through REDIS_OPTIONS)."""
    return replace(RedisSettings.from_dsn(settings.redis_url), conn_timeout=REDIS_TIMEOUT_S)


REDIS_SETTINGS = redis_settings(get_settings())


class WorkerSettings:
    functions: ClassVar[list[Any]] = [
        refresh_progress_records,
        process_upload,
        func(build_data_export, timeout=EXPORT_JOB_TIMEOUT_S),
        purge_account,
    ]
    cron_jobs: ClassVar[list[Any]] = [
        # Hourly, at a minute other cron users rarely pick. A run asks Apple about at most RECHECK_BATCH (50)
        # rows at up to 10 s each, so it ends well within 10 min (arq's default 5 min could cut it short).
        cron(reconcile_subscriptions, minute=17, timeout=RECONCILE_TIMEOUT_S),
        # Nightly, 03:11 in India (21:41 UTC), when hardly anyone trains.
        cron(purge_expired, hour=21, minute=41, timeout=PURGE_TIMEOUT_S),
        # Every minute, for the queue depth metric and its alarm.
        cron(report_queue_depth, second=7),
    ]
    job_timeout = UPLOAD_JOB_TIMEOUT_S
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = REDIS_SETTINGS
    # Job arguments hold codes and user ids; keep nothing once a job is done.
    keep_result = 0


class EmailWorkerSettings:
    functions: ClassVar[list[Any]] = [send_email]
    queue_name = EMAIL_QUEUE
    on_startup = email_startup
    redis_settings = REDIS_SETTINGS
    keep_result = 0
    max_tries = EMAIL_MAX_TRIES


class VideoWorkerSettings:
    functions: ClassVar[list[Any]] = [process_upload]
    queue_name = VIDEO_QUEUE
    # One encode at a time: each takes two CPU threads and up to 1.5 GiB (services/video.py).
    max_jobs = 1
    job_timeout = VIDEO_JOB_TIMEOUT_S
    job_completion_wait = VIDEO_STOP_GRACE_S - 10
    on_startup = video_startup
    on_shutdown = shutdown
    redis_settings = REDIS_SETTINGS
    keep_result = 0
