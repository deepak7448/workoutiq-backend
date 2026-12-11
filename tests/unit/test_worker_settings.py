"""The worker settings as arq reads them: only a class's own attributes count."""

from typing import Any, cast

import pytest
from arq import worker

from app.clients.email import EMAIL_QUEUE
from app.worker import main as worker_main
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


def test_emails_have_their_own_queue_and_worker() -> None:
    progress = get_kwargs(worker_main.WorkerSettings)
    email = get_kwargs(worker_main.EmailWorkerSettings)

    assert email["queue_name"] == EMAIL_QUEUE
    assert email["max_tries"] == 3  # the spec's retry budget for an email
    assert "queue_name" not in progress  # arq's default queue
    assert [job.__name__ for job in email["functions"]] == ["send_email"]
    assert [job.__name__ for job in progress["functions"]] == [
        "refresh_progress_records",
        "process_upload",
    ]


def test_subscriptions_are_reconciled_hourly() -> None:
    (job,) = get_kwargs(worker_main.WorkerSettings)["cron_jobs"]

    assert job.name == "cron:reconcile_subscriptions"
    assert job.minute == 17
    assert job.hour is None  # every hour


async def test_a_failed_reconcile_names_only_the_error_type() -> None:
    def broken_sessionmaker() -> None:
        raise RuntimeError("row value 2000001")

    ctx = {"sessionmaker": broken_sessionmaker, "play_billing": None, "app_store": None}

    with pytest.raises(ReconcileFailed) as raised:
        await reconcile_subscriptions(ctx)

    assert str(raised.value) == "RuntimeError"
    assert raised.value.__cause__ is None
