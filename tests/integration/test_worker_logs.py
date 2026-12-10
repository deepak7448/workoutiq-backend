"""The email worker: it runs jobs without their address or code reaching any log line, on its own queue so
codes never wait behind other jobs."""

import logging
from datetime import timedelta

import pytest
from arq.connections import ArqRedis, RedisSettings, create_pool
from arq.worker import Worker

from app.clients.email import EMAIL_QUEUE, EmailMessage, QueuedEmailClient, SmtpEmail
from app.core.config import Settings
from app.worker import main as worker_main
from tests.conftest import LocalSmtp
from tests.fakes import FakeEmailClient

pytestmark = pytest.mark.integration

EMAIL = "asha@example.com"
CODE = "482915"


async def email_worker(settings: Settings, max_burst_jobs: int = -1) -> tuple[ArqRedis, Worker]:
    redis = await create_pool(RedisSettings.from_dsn(settings.redis_url))
    await redis.delete(EMAIL_QUEUE, "arq:queue")
    worker = Worker(
        functions=worker_main.EmailWorkerSettings.functions,
        queue_name=worker_main.EmailWorkerSettings.queue_name,
        on_startup=worker_main.email_startup,
        max_tries=worker_main.EmailWorkerSettings.max_tries,
        redis_pool=redis,
        burst=True,
        max_burst_jobs=max_burst_jobs,
        keep_result=0,
        poll_delay=0.01,
    )
    return redis, worker


async def test_email_job_logs_neither_address_nor_code(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    outbox = FakeEmailClient()
    monkeypatch.setattr(worker_main, "email_client", lambda settings: outbox)  # the real startup, fake email
    redis, worker = await email_worker(settings)
    await QueuedEmailClient(redis, expires=timedelta(minutes=10)).send(
        EmailMessage(to=EMAIL, template="verify_email", params={"code": CODE})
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


@pytest.mark.parametrize("reply", ["250 OK", f"550 No such user {EMAIL}"])
async def test_smtp_sends_and_refusals_log_neither_address_code_nor_body(
    local_smtp: LocalSmtp,
    reply: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    local_smtp.inbox.data_reply = reply
    monkeypatch.setattr(worker_main, "email_client", lambda settings: SmtpEmail(local_smtp.settings))
    redis, worker = await email_worker(local_smtp.settings)
    await QueuedEmailClient(redis, expires=timedelta(minutes=10)).send(
        EmailMessage(to=EMAIL, template="verify_email", params={"code": CODE})
    )
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.CRITICAL, logger="mail.log")  # the test server's own log names the address

    try:
        await worker.main()
    finally:
        await worker.close()

    assert len(local_smtp.inbox.received) == (1 if reply == "250 OK" else 0)
    logged = caplog.text + capsys.readouterr().out
    assert "verify_email" in logged  # the outcome is logged, by template
    for secret in (EMAIL, "asha", CODE, "Confirm your email"):
        assert secret not in logged


async def test_an_email_goes_out_while_rebuilds_are_queued(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    outbox = FakeEmailClient()
    monkeypatch.setattr(worker_main, "email_client", lambda settings: outbox)
    redis, worker = await email_worker(settings)
    for revision in range(40):
        await redis.enqueue_job("refresh_progress_records", "a-user", revision)
    await QueuedEmailClient(redis, expires=timedelta(minutes=10)).send(
        EmailMessage(to=EMAIL, template="verify_email", params={"code": CODE})
    )

    try:
        await worker.main()
    finally:
        await worker.close()

    assert outbox.last_code(EMAIL) == CODE
    assert await redis.zcard("arq:queue") == 40  # the rebuilds wait for their own worker


async def test_an_email_job_expires_with_its_code_even_when_retried(
    local_smtp: LocalSmtp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job holds the address and the code: its key dies with the code (10 min), and a retry doesn't
    extend that."""
    local_smtp.inbox.data_reply = "451 Try again later"
    monkeypatch.setattr(worker_main, "email_client", lambda settings: SmtpEmail(local_smtp.settings))
    redis, worker = await email_worker(local_smtp.settings, max_burst_jobs=1)
    await QueuedEmailClient(redis, expires=timedelta(minutes=10)).send(
        EmailMessage(to=EMAIL, template="verify_email", params={"code": CODE})
    )
    [job_id] = await redis.zrange(EMAIL_QUEUE, 0, -1)
    job_key = b"arq:job:" + job_id
    before = await redis.pttl(job_key)

    try:
        await worker.main()
    finally:
        await worker.close()

    after = await redis.pttl(job_key)
    assert 0 < before <= 600_000
    assert 0 < after <= before  # still there, waiting for its retry, and not extended
    assert worker.jobs_retried == 1
    assert await redis.zscore(EMAIL_QUEUE, job_id) is not None
