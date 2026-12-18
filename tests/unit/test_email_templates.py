"""The email templates (app/templates/email/): both parts, escaping, the email head, and the previews."""

import jinja2
import pytest

from app.clients.email import ConsoleEmail, EmailMessage, Template, render, to_mime
from app.core.config import Settings
from scripts.email_previews import SAMPLE_CODE, SAMPLES, preview_settings, previews

pytestmark = pytest.mark.unit

PREHEADERS = {
    "verify_email": "Enter this code to finish signing up. It expires in 10 minutes.",
    "reset_password": "Use this code to set a new password. It expires in 10 minutes.",
    "change_email": "Enter this code to change your email. It expires in 10 minutes.",
    "email_changed": "Your account now uses a different email.",
    "new_sign_in": "Your account was signed in on another device.",
    "account_exists": "This email already has a workoutIQ account.",
    "export_ready": "Download it from the app within 24 hours.",
    "account_deleted": "Your account is closed and its data is being erased.",
}


def message(template: Template, **params: str) -> EmailMessage:
    return EmailMessage(to="asha@example.com", template=template, params=params or SAMPLES[template])


@pytest.mark.parametrize("template", list(SAMPLES))
def test_each_email_renders_a_complete_text_and_html_part(template: Template) -> None:
    rendered = render(message(template), preview_settings())

    for part in (rendered.subject, rendered.text, rendered.html):
        assert "{{" not in part
        assert "{%" not in part
    assert "workoutIQ" in rendered.subject
    assert '<html lang="en">' in rendered.html
    assert '<meta name="color-scheme" content="light dark">' in rendered.html
    assert f"<title>{rendered.subject}</title>" in rendered.html
    assert f'mso-hide:all;">{PREHEADERS[template]}' in rendered.html
    assert "© workoutIQ" in rendered.text
    # No images, links or scripts unless EMAIL_LOGO_URL / APP_PUBLIC_URL are set.
    for absent in ("<img", "href=", "<script", "http"):
        assert absent not in rendered.html


@pytest.mark.parametrize("template", ["verify_email", "reset_password", "change_email"])
def test_the_code_is_in_both_parts_but_never_the_subject(template: Template) -> None:
    rendered = render(message(template), preview_settings())

    assert SAMPLE_CODE not in rendered.subject  # subjects show in notifications and lock screens
    assert SAMPLE_CODE in rendered.text
    assert f">{SAMPLE_CODE}</td>" in rendered.html  # the code panel, as copyable text


def test_params_are_escaped_in_the_html() -> None:
    rendered = render(message("verify_email", code="<script>alert(1)</script>"), preview_settings())

    assert "<script>" not in rendered.html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered.html


def test_new_sign_in_names_the_client_and_the_utc_time() -> None:
    rendered = render(
        message("new_sign_in", client_name="the admin site", signed_in_at="2026-12-10T19:35+05:30"),
        preview_settings(),
    )

    line = "Your account was signed in on the admin site at 10 Dec 2026, 14:05 UTC."
    assert line in rendered.text
    assert line in rendered.html
    assert "If this wasn't you, reset your password now." in rendered.text


def test_a_client_name_is_escaped_in_the_html() -> None:
    rendered = render(
        message("new_sign_in", client_name="<b>the app</b>", signed_in_at="2026-12-10T14:05+00:00"),
        preview_settings(),
    )

    assert "<b>" not in rendered.html
    assert "&lt;b&gt;the app&lt;/b&gt;" in rendered.html


def test_a_missing_param_fails_instead_of_sending_a_blank_code() -> None:
    with pytest.raises(jinja2.UndefinedError):
        render(EmailMessage(to="asha@example.com", template="verify_email", params={}), preview_settings())


def test_the_button_and_logo_appear_only_when_configured(settings: Settings) -> None:
    branded = settings.model_copy(
        update={
            "app_public_url": "https://app.example.com",
            "email_logo_url": "https://cdn.example.com/l.png",
        }
    )

    rendered = render(message("verify_email"), branded)

    assert 'href="https://app.example.com"' in rendered.html
    assert '<img src="https://cdn.example.com/l.png"' in rendered.html
    assert "Open workoutIQ: https://app.example.com" in rendered.text


def test_the_mime_message_is_text_then_html() -> None:
    rendered = render(message("verify_email"), preview_settings())

    mime = to_mime("workoutIQ <no-reply@example.com>", "asha@example.com", rendered)

    assert mime.get_content_type() == "multipart/alternative"
    assert [part.get_content_type() for part in mime.iter_parts()] == ["text/plain", "text/html"]


async def test_console_prints_the_text_part(settings: Settings, capsys: pytest.CaptureFixture[str]) -> None:
    await ConsoleEmail(settings.model_copy(update={"env": "dev"})).send(message("verify_email"))

    printed = capsys.readouterr().out
    assert "subject=Confirm your workoutIQ email" in printed
    assert "This code expires in 10 minutes." in printed
    assert "<html" not in printed


def test_the_previews_in_docs_are_up_to_date() -> None:
    for path, html in previews().items():
        assert path.read_text() == html, f"{path.name} is stale: run `make email-previews`"
