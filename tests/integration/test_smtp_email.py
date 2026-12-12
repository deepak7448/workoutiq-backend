"""The SMTP client against a real mail server on localhost (aiosmtpd): what arrives, and which failures the
`send_email` job retries."""

import email.message

import pytest
from arq.worker import Retry

from app.clients.email import EmailMessage, SmtpEmail, Template
from app.core.config import Settings
from app.worker.main import EmailSendFailed, send_email
from tests.conftest import LocalSmtp

pytestmark = pytest.mark.integration

EMAIL = "asha@example.com"
CODE = "482915"


def text_and_html(mime: email.message.EmailMessage) -> tuple[str, str]:
    text = mime.get_body(preferencelist=("plain",))
    html = mime.get_body(preferencelist=("html",))
    assert text is not None
    assert html is not None
    return text.get_content(), html.get_content()


@pytest.mark.parametrize(
    ("template", "params", "subject", "expected"),
    [
        ("verify_email", {"code": CODE}, "Confirm your workoutIQ email", CODE),
        ("reset_password", {"code": CODE}, "Reset your workoutIQ password", CODE),
        (
            "new_sign_in",
            {"client_name": "the app", "signed_in_at": "2026-12-10T08:30+00:00"},
            "New sign-in to your workoutIQ account",
            "signed in on the app at 10 Dec 2026, 08:30 UTC",
        ),
        ("account_exists", {}, "Your workoutIQ account", "already has a workoutIQ account"),
        ("export_ready", {"hours": "24"}, "Your workoutIQ data export is ready", "kept for 24 hours"),
    ],
)
async def test_each_email_arrives_as_text_and_html(
    local_smtp: LocalSmtp, template: Template, params: dict[str, str], subject: str, expected: str
) -> None:
    await SmtpEmail(local_smtp.settings).send(EmailMessage(to=EMAIL, template=template, params=params))

    [received] = local_smtp.inbox.received
    assert received["To"] == EMAIL
    assert received["From"] == "workoutIQ <no-reply@example.com>"
    assert received["Subject"] == subject
    text, html = text_and_html(received)
    assert expected in text
    assert expected in html
    assert received.get_content_type() == "multipart/alternative"
    assert "http" not in text  # no links by default: nothing to track or phish with


async def run_job(settings: Settings, job_try: int = 1) -> None:
    context = {"email": SmtpEmail(settings), "job_try": job_try}
    await send_email(context, EMAIL, "verify_email", {"code": CODE})


@pytest.mark.parametrize("reply_at", ["rcpt_reply", "data_reply"])
async def test_a_temporary_refusal_is_retried_later(local_smtp: LocalSmtp, reply_at: str) -> None:
    setattr(local_smtp.inbox, reply_at, "451 Try again later")

    with pytest.raises(Retry) as retry:
        await run_job(local_smtp.settings, job_try=2)

    assert retry.value.defer_score == 60_000  # 30 s, then 60 s
    assert retry.value.__suppress_context__


@pytest.mark.parametrize("reply_at", ["rcpt_reply", "data_reply"])
async def test_a_permanent_refusal_is_not_retried(local_smtp: LocalSmtp, reply_at: str) -> None:
    setattr(local_smtp.inbox, reply_at, f"550 No such user {EMAIL}")

    with pytest.raises(EmailSendFailed) as error:
        await run_job(local_smtp.settings)

    assert str(error.value) == "rejected 550"  # the server's text quotes the address; it isn't kept
    assert error.value.__suppress_context__


async def test_a_slow_server_times_out_and_is_retried(local_smtp: LocalSmtp) -> None:
    local_smtp.inbox.delay_s = 2  # longer than the test timeout of 0.5 s

    with pytest.raises(Retry):
        await run_job(local_smtp.settings)


async def test_no_server_is_retried(local_smtp: LocalSmtp) -> None:
    unreachable = local_smtp.settings.model_copy(update={"smtp_port": 1})

    with pytest.raises(Retry):
        await run_job(unreachable)
