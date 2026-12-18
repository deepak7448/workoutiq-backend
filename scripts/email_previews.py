"""Writes docs/email-previews/<template>.html with sample values (`make email-previews`) to open in a browser.
A test keeps them up to date with app/templates/email/."""

from pathlib import Path

from app.clients.email import EmailMessage, Template, render
from app.core.config import Settings, get_settings

PREVIEW_DIR = Path(__file__).resolve().parents[1] / "docs" / "email-previews"
SAMPLE_CODE = "123456"
SAMPLES: dict[Template, dict[str, str]] = {
    "verify_email": {"code": SAMPLE_CODE},
    "reset_password": {"code": SAMPLE_CODE},
    "change_email": {"code": SAMPLE_CODE},
    "email_changed": {"support_email": "privacy@example.com"},
    "new_sign_in": {"client_name": "the app", "signed_in_at": "2026-12-10T14:05+00:00"},
    "account_exists": {},
    "export_ready": {"hours": "24"},
    "account_deleted": {"support_email": "privacy@example.com"},
}


def preview_settings() -> Settings:
    # The defaults (no button, no logo), whatever the local .env says.
    return get_settings().model_copy(update={"app_public_url": None, "email_logo_url": None})


def previews() -> dict[Path, str]:
    settings = preview_settings()
    return {
        PREVIEW_DIR / f"{template}.html": render(
            EmailMessage(to="you@example.com", template=template, params=params), settings
        ).html
        for template, params in SAMPLES.items()
    }


if __name__ == "__main__":
    PREVIEW_DIR.mkdir(exist_ok=True)
    for path, html in previews().items():
        path.write_text(html)
        print(path)
