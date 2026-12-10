import pytest
from arq.worker import Retry

from app.clients.email import EmailMessage
from app.worker.main import EmailSendFailed, send_email
from tests.fakes import FakeEmailClient

pytestmark = pytest.mark.unit


async def test_send_email_job_hands_the_message_to_the_client() -> None:
    outbox = FakeEmailClient()

    await send_email({"email": outbox, "job_try": 1}, "asha@example.com", "verify_email", {"code": "123456"})

    assert outbox.last_code("asha@example.com") == "123456"


class FailingEmailClient:
    async def send(self, message: EmailMessage) -> None:
        raise ConnectionError(f"provider refused {message.to}")


async def test_a_failed_send_is_retried_without_its_message(capsys: pytest.CaptureFixture[str]) -> None:
    context = {"email": FailingEmailClient(), "job_try": 1}

    with pytest.raises(Retry) as retry:
        await send_email(context, "asha@example.com", "verify_email", {"code": "123456"})

    assert retry.value.defer_score == 30_000
    assert retry.value.__suppress_context__  # the server's exception isn't printed with it
    assert "asha" not in capsys.readouterr().out


class BrokenTemplateClient:
    async def send(self, message: EmailMessage) -> None:
        raise KeyError("code")


async def test_a_bug_fails_at_once_instead_of_retrying() -> None:
    context = {"email": BrokenTemplateClient(), "job_try": 1}

    with pytest.raises(EmailSendFailed) as error:
        await send_email(context, "asha@example.com", "verify_email", {})

    assert str(error.value) == "KeyError"
    assert error.value.__suppress_context__
