"""The worker settings as arq reads them: only a class's own attributes count."""

from typing import Any, cast

import pytest
from arq import worker
from structlog.testing import capture_logs

from app.clients.email import EMAIL_QUEUE
from app.core.config import Settings
from app.services.export import LOST_EXPORT_HOURS
from app.worker import main as worker_main
from app.worker.jobs.export import EXPORT_MAX_TRIES, RETRY_STEP_S
from app.worker.jobs.queues import report_queue_depth
from app.worker.jobs.subscriptions import ReconcileFailed, reconcile_subscriptions

pytestmark = pytest.mark.unit


def get_kwargs(settings: type) -> dict[str, Any]:
    """arq's own reader (its type hints are wrong: values typed as NameError)."""
    return cast(dict[str, Any], worker.get_kwargs(settings))


@pytest.mark.parametrize(
    ("settings", "startup"),
    [
        (worker_main.WorkerSettings, worker_main.startup),
        (worker_main.EmailWorkerSettings, worker_main.email_startup),  # no database
    ],
)
def test_each_worker_has_our_redis_startup_and_no_kept_results(settings: type, startup: object) -> None:
    kwargs = get_kwargs(settings)

    assert kwargs["redis_settings"] is worker_main.REDIS_SETTINGS
    assert kwargs["on_startup"] is startup
    assert kwargs["keep_result"] == 0


def test_the_workers_redis_has_the_connect_timeout(settings: Settings) -> None:
    other = settings.model_copy(update={"redis_url": "redis://user:secret@redis.example.com:6380/3"})

    redis = worker_main.redis_settings(other)

    assert (redis.host, redis.port, redis.database, redis.ssl) == ("redis.example.com", 6380, 3, False)
    assert redis.conn_timeout == 2


def test_emails_have_their_own_queue_and_worker() -> None:
    progress = get_kwargs(worker_main.WorkerSettings)
    email = get_kwargs(worker_main.EmailWorkerSettings)

    assert email["queue_name"] == EMAIL_QUEUE
    assert email["max_tries"] == 3  # the spec's retry budget for an email
    assert "queue_name" not in progress  # arq's default queue
    assert [job.__name__ for job in email["functions"]] == ["send_email"]
    jobs = {
        job.name if isinstance(job, worker.Function) else job.__name__: job for job in progress["functions"]
    }
    assert list(jobs) == ["refresh_progress_records", "process_upload", "build_data_export", "purge_account"]
    # The export has its own timeout; its build stops itself CHECK_MARGIN_S earlier and marks the row failed.
    assert jobs["build_data_export"].timeout_s == worker_main.EXPORT_JOB_TIMEOUT_S


def test_subscriptions_are_reconciled_hourly_and_expired_data_purged_nightly() -> None:
    reconcile, purge, _ = get_kwargs(worker_main.WorkerSettings)["cron_jobs"]

    assert reconcile.name == "cron:reconcile_subscriptions"
    assert reconcile.minute == 17
    assert reconcile.hour is None  # every hour
    assert purge.name == "cron:purge_expired"
    assert (purge.hour, purge.minute) == (21, 41)  # once a day, 03:11 in India


async def test_a_failed_reconcile_names_only_the_error_type() -> None:
    def broken_sessionmaker() -> None:
        raise RuntimeError("row value 2000001")

    ctx = {"sessionmaker": broken_sessionmaker, "play_billing": None, "app_store": None}

    with pytest.raises(ReconcileFailed) as raised:
        await reconcile_subscriptions(ctx)

    assert str(raised.value) == "RuntimeError"
    assert raised.value.__cause__ is None


def test_an_export_is_called_lost_only_after_its_job_could_have_finished() -> None:
    """Every try at its time limit, plus arq's waits between them (30 s, then 60 s)."""
    waits_s = sum(RETRY_STEP_S * job_try for job_try in range(1, EXPORT_MAX_TRIES))
    longest_s = EXPORT_MAX_TRIES * worker_main.EXPORT_JOB_TIMEOUT_S + waits_s

    assert longest_s < LOST_EXPORT_HOURS * 3600


def test_queue_depth_is_reported_every_minute() -> None:
    *_, depth = get_kwargs(worker_main.WorkerSettings)["cron_jobs"]

    assert depth.name == "cron:report_queue_depth"
    assert (depth.hour, depth.minute, depth.second) == (None, None, 7)


class FakePipeline:
    def __init__(self) -> None:
        self.asked: list[str] = []

    async def __aenter__(self) -> "FakePipeline":
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    def zcard(self, queue: str) -> None:
        self.asked.append(queue)

    async def execute(self) -> list[int]:
        return [3, 0, 1]


class FakeRedis:
    def __init__(self) -> None:
        self.pipe = FakePipeline()

    def pipeline(self, transaction: bool) -> FakePipeline:
        return self.pipe


async def test_queue_depth_is_one_log_line() -> None:
    redis = FakeRedis()

    with capture_logs() as logs:
        await report_queue_depth({"redis": redis})

    assert redis.pipe.asked == ["arq:queue", "arq:email", "arq:video"]
    assert logs == [{"event": "queue_depth", "log_level": "info", "default": 3, "email": 0, "video": 1}]


def test_the_video_worker_lets_an_encode_finish_on_a_deploy() -> None:
    video = get_kwargs(worker_main.VideoWorkerSettings)

    assert video["queue_name"] == "arq:video"
    assert 0 < video["job_completion_wait"] < worker_main.VIDEO_STOP_GRACE_S  # stopTimeout in infra/
