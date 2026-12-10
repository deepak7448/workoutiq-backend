from pydantic import BaseModel


class AppConfig(BaseModel):
    """What the phone reads at start (ARCHITECTURE §15). The phone decides what to show."""

    coach_enabled: bool
    form_check_enabled: bool
    maintenance_message: str
    min_app_version: str
    # The DPDP grievance contact is still open (DECISIONS D-11).
    grievance_contact: str | None
