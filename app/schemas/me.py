import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.core.errors import invalid_field
from app.core.messages import FieldError
from app.core.permissions import Role

ADULT_AGE = 18


def age_on(today: date, born: date) -> int:
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def check_adult(born: date) -> date:
    # 18+ only (pending.md "Decided" 2026-12-06), which keeps us out of DPDP's parental-consent duties.
    if age_on(datetime.now(UTC).date(), born) < ADULT_AGE:
        raise invalid_field(FieldError.AGE_UNDER_18, min=ADULT_AGE)
    return born


AdultBirthDate = Annotated[date, AfterValidator(check_adult)]
FullName = Annotated[str, Field(min_length=1, max_length=80)]
HeightCm = Annotated[Decimal, Field(ge=50, le=272, max_digits=4, decimal_places=1)]
Sex = Literal["male", "female"]
UserStatus = Literal["active", "suspended", "deleted"]


class Profile(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    full_name: str | None
    date_of_birth: date | None
    height_cm: float | None  # a JSON number for the apps; stored as numeric(4,1)
    sex_for_formulas: Sex | None
    anatomical_model: Sex
    units: Literal["kg", "lb"]


class ProfileUpdate(BaseModel):
    """PATCH: only the fields sent are changed (the service reads `exclude_unset`, so the defaults below are
    never written); null clears an optional field."""

    model_config = ConfigDict(extra="forbid")

    full_name: FullName | None = None
    date_of_birth: AdultBirthDate | None = None
    height_cm: HeightCm | None = None
    sex_for_formulas: Sex | None = None
    anatomical_model: Sex = "male"
    units: Literal["kg", "lb"] = "kg"


class Settings(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    theme: Literal["dark", "light", "system"]
    language: Literal["en", "hi"]
    hr_to_account: bool
    activity_to_account: bool


class SettingsUpdate(BaseModel):
    """Partial, like ProfileUpdate."""

    model_config = ConfigDict(extra="forbid")

    theme: Literal["dark", "light", "system"] = "dark"
    language: Literal["en", "hi"] = "en"
    hr_to_account: bool = False
    activity_to_account: bool = False


class Me(BaseModel):
    id: uuid.UUID
    email: str
    email_verified: bool
    role: Role
    plan: Literal["free", "premium"]
    status: UserStatus
    profile: Profile
    # The onboarding answers (`user_goals`) arrive with PUT /v1/me/goals in phase 5.
    goals: None = None
    settings: Settings


# The notices the apps show and the person accepts with POST /v1/me/consents.
NoticeKind = Literal["terms", "privacy_notice"]
# heart_rate and activity: given and withdrawn only by their "Save … to your account" switches (C8), never
# posted.
ConsentKind = Literal["terms", "privacy_notice", "heart_rate", "activity"]
ConsentVersion = Annotated[str, Field(min_length=1, max_length=20)]
# The wording of the switch the person agrees to (copy_app `hr_sync`); bump it when that wording changes.
HEART_RATE_NOTICE_VERSION = "v1"
# The same for "Save activity to your account" (copy_app, to be written; DECISIONS D-8).
ACTIVITY_NOTICE_VERSION = "v1"


class ConsentCreate(BaseModel):
    kind: NoticeKind
    version: ConsentVersion


class Consent(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    kind: ConsentKind
    version: str
    accepted_at: datetime
    withdrawn_at: datetime | None


class ConsentList(BaseModel):
    items: list[Consent]
