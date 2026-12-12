import json

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.models.auth import AuditLog
from app.models.configuration import ConfigKey
from app.schemas.meta import CONFIG_DEFAULTS
from app.seed.__main__ import set_config
from tests.conftest import Api, running_app
from tests.helpers import save_config
from tests.integration.test_admin_config import patch, staff_headers

pytestmark = pytest.mark.integration


async def test_app_config_defaults_come_from_the_code(api: Api) -> None:
    response = await api.client.get("/api/v1/meta/app-config")

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "public, max-age=60"
    body = response.json()
    assert body["coach_enabled"] == CONFIG_DEFAULTS[ConfigKey.COACH_ENABLED]
    assert body["min_app_version"] == CONFIG_DEFAULTS[ConfigKey.MIN_APP_VERSION]
    assert body["grievance_contact"] is None
    # The phone checks a workout against these before saving it; the daily caps and email names stay private.
    assert body["limits"] == {"workout": CONFIG_DEFAULTS[ConfigKey.LIMITS]["workout"]}  # type: ignore[call-overload,index]
    assert "client_names" not in body
    # The phone needs these to check a photo and gate the progress ranges before calling.
    assert body["plans"] == CONFIG_DEFAULTS[ConfigKey.PLANS]
    assert body["uploads"] == {"photo_max_mb": 10, "max_photos_total": 1000, "new_photos": 20}


async def test_saved_config_wins(api: Api) -> None:
    await save_config(api, ConfigKey.COACH_ENABLED, False)
    await save_config(api, ConfigKey.LIMITS, {"workout": {"max_kg": 500}, "daily": {"workouts": 20}})

    body = (await api.client.get("/api/v1/meta/app-config")).json()

    assert body["coach_enabled"] is False
    assert body["limits"]["workout"]["max_kg"] == 500
    assert body["limits"]["workout"]["max_reps"] == 3600


# --- the grievance contact (DECISIONS D-11) ---

CONTACT = {
    "officer_name": "Meera Iyer",
    "email": "privacy@example.com",
    "privacy_notice_version": "v1",
    "breach_contact_email": "security@example.com",
}


async def test_the_privacy_screen_shows_the_contact_without_the_breach_address(api: Api) -> None:
    headers = await staff_headers(api)

    cleared = await patch(api, headers, "grievance_contact", None)
    saved = await patch(api, headers, "grievance_contact", CONTACT)
    body = (await api.client.get("/api/v1/meta/app-config")).json()

    assert cleared.status_code == 422  # once set it can be changed, never emptied
    assert cleared.json()["error"]["fields"]["value"]["key"] == "errors.field_required"
    assert saved.status_code == 200, saved.text
    assert body["grievance_contact"] == {
        "officer_name": "Meera Iyer",
        "email": "privacy@example.com",
        "privacy_notice_version": "v1",
    }


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("officer_name", "Meera\nIyer"),
        ("officer_name", "Meera\u200bIyer"),  # zero-width space
        ("officer_name", "Meera\u200eIyer"),  # left-to-right mark
        ("officer_name", "Meera\u202eIyer"),  # right-to-left override
        ("officer_name", "Meera\x00Iyer"),
        ("officer_name", "<b>Meera</b>"),  # a plain name: no markup, no link
        ("officer_name", "Meera > Iyer"),
        ("officer_name", "Claim at https://evil.example"),
        ("privacy_notice_version", "v1\n\u202eevil"),
        ("privacy_notice_version", "v1\x00"),  # a 422, never the database's 500 (jsonb has no NUL)
        ("privacy_notice_version", "v 1"),
        ("privacy_notice_version", "v" * 21),
    ],
)
async def test_contact_text_is_one_plain_line_with_nothing_hidden(api: Api, field: str, value: str) -> None:
    headers = await staff_headers(api)

    refused = await patch(api, headers, "grievance_contact", CONTACT | {field: value})

    assert refused.status_code == 422
    assert list(refused.json()["error"]["fields"]) == [f"grievance_contact.{field}"]


async def test_the_audit_names_only_the_contact_fields_that_changed(api: Api) -> None:
    """The contact names a person and their email; the audit log, kept 2 years, holds only field names."""
    headers = await staff_headers(api)

    await patch(api, headers, "grievance_contact", CONTACT)
    await patch(api, headers, "grievance_contact", CONTACT | {"email": "dpo@example.com"})

    async with api.db() as session:
        details = list(
            await session.scalars(
                select(AuditLog.details).where(AuditLog.action == "config.set").order_by(AuditLog.created_at)
            )
        )
    assert details == [
        {"changed": ["breach_contact_email", "email", "officer_name", "privacy_notice_version"]},
        {"changed": ["email"]},
    ]
    assert "Meera" not in json.dumps(details)


async def test_production_refuses_to_start_without_a_contact(api: Api, settings: Settings) -> None:
    # model_copy skips the production checks on secrets; only the contact is under test here.
    production = settings.model_copy(update={"env": "prod"})

    with pytest.raises(RuntimeError, match="grievance_contact"):
        async with running_app(production):
            pass
    await set_config(settings, "grievance_contact", json.dumps(CONTACT))  # `python -m app.seed --set`
    async with running_app(production) as (_, client):
        assert (await client.get("/api/v1/meta/app-config")).json()["grievance_contact"]["officer_name"]
    async with api.db() as session:
        row = await session.scalar(select(AuditLog).where(AuditLog.action == "config.set"))
    assert row is not None
    assert (row.actor_user_id, row.actor_role) == (None, "system")
