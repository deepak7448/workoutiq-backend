import pytest

from app.clients.email import EmailMessage
from app.worker.main import EmailSendFailed, send_email
from tests.fakes import FakeEmailClient

pytestmark = pytest.mark.unit


async def test_send_email_job_hands_the_message_to_the_client() -> None:
    outbox = FakeEmailClient()

    await send_email({"email": outbox}, "asha@example.com", "verify_email", {"code": "123456"})

    assert outbox.last_code("asha@example.com") == "123456"


class FailingEmailClient:
    async def send(self, message: EmailMessage) -> None:
        raise ConnectionError(f"provider refused {message.to}")


async def test_a_failed_send_hides_the_providers_message(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(EmailSendFailed) as error:
        await send_email(
            {"email": FailingEmailClient()}, "asha@example.com", "verify_email", {"code": "123456"}
        )

    assert "asha" not in str(error.value)
    assert error.value.__suppress_context__  # the provider's exception isn't printed with it
    assert "asha" not in capsys.readouterr().out
