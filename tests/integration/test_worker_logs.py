"""The email job runs through a real arq worker without its address or code reaching any log line."""

import logging
from datetime import timedelta

import pytest
from arq.connections import RedisSettings, create_pool
from arq.worker import Worker

from app.clients.email import EmailMessage, QueuedEmailClient
from app.core.config import Settings
from app.worker import main as worker_main
from tests.fakes import FakeEmailClient

pytestmark = pytest.mark.integration

EMAIL = "asha@example.com"
CODE = "482915"
QUEUE = "test:email-logs"


async def test_email_job_logs_neither_address_nor_code(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    outbox = FakeEmailClient()
    monkeypatch.setattr(worker_main, "ConsoleEmailClient", lambda env: outbox)  # the real startup, fake email
    redis = await create_pool(RedisSettings.from_dsn(settings.redis_url), default_queue_name=QUEUE)
    await QueuedEmailClient(redis, expires=timedelta(minutes=10)).send(
        EmailMessage(to=EMAIL, template="verify_email", params={"code": CODE})
    )
    worker = Worker(
        functions=[worker_main.send_email],
        on_startup=worker_main.startup,
        redis_pool=redis,
        queue_name=QUEUE,
        burst=True,
        keep_result=0,
        poll_delay=0.01,
    )
    caplog.set_level(logging.DEBUG)

    try:
        await worker.main()
    finally:
        await worker.close()

    assert outbox.last_code(EMAIL) == CODE  # the job ran
    logged = caplog.text + capsys.readouterr().out
    assert EMAIL not in logged
    assert CODE not in logged
