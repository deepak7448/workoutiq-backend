import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.core.errors import invalid_field
from app.core.messages import FieldError
from app.core.permissions import Role
from app.models.auth import DIET_MODIFIERS, DIET_TYPES, EQUIPMENT_PRESETS, EXPERIENCE, GOALS
from app.schemas.catalogue import Key
from app.schemas.nutrition import Meal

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
# onboarding.json: the person's answer is kept as given. Formulas use only male/female; the others mean
# "not known" (calculators.json prefill_rule).
SexForFormulas = Literal["male", "female", "prefer_not_to_say"]
UserStatus = Literal["active", "suspended", "deleted"]


class Profile(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    full_name: str | None
    date_of_birth: date | None
    height_cm: float | None  # a JSON number for the apps; stored as numeric(4,1)
    sex_for_formulas: SexForFormulas | None
    anatomical_model: Sex
    units: Literal["kg", "lb"]
    # The catalogue program the person follows (PUT /v1/me/active-program), null for none.
    active_program_id: str | None = None
    # A 5-minute link to the person's photo (private bucket), null when there is none.
    avatar_url: str | None = None


class ProfileUpdate(BaseModel):
    """PATCH: only the fields sent are changed (the service reads `exclude_unset`, so the defaults below are
    never written); null clears an optional field."""

    model_config = ConfigDict(extra="forbid")

    full_name: FullName | None = None
    date_of_birth: AdultBirthDate | None = None
    height_cm: HeightCm | None = None
    sex_for_formulas: SexForFormulas | None = None
    anatomical_model: Sex = "male"
    units: Literal["kg", "lb"] = "kg"


class PlanItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    food_id: Key
    portion_id: Key
    # For one serving: an amount of up to 1000 g for half a serving is 2000 here.
    quantity: Annotated[float, Field(gt=0, le=2000)]


class PlanMeal(BaseModel):
    """A meal of a plan as the person changed it, or their own meal. Without items: removed from the plan."""

    model_config = ConfigDict(extra="forbid")

    servings: Annotated[float, Field(ge=0.5, le=4)]
    items: Annotated[list[PlanItem], Field(max_length=200)]
    slot: Meal | None = None  # an own meal only: the meal of the day it is logged as
    name: Annotated[str, Field(min_length=1, max_length=40, pattern=r"^[^\x00]+$")] | None = None


# Meal plan key → meal key (breakfast … dinner, or the phone's id of an own meal) → the meal. Not checked
# against the catalogue: the app leaves out what it doesn't know.
PlanEdits = dict[Key, Annotated[dict[Key, PlanMeal], Field(max_length=40)]]


Weekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
# Program key → weekday → routine key: the days the person trains on; a day left out is a rest day. Not
# checked against the catalogue either.
ProgramDays = dict[Key, dict[Weekday, Key]]


class Settings(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    theme: Literal["dark", "light", "system"]
    language: Literal["en", "hi"]
    hr_to_account: bool
    activity_to_account: bool
    water_target_glasses: int | None  # of 250 ml; null: the app's suggestion
    saved_muscles: list[str]
    meal_plans: PlanEdits
    saved_programs: list[str]
    program_days: ProgramDays


class SettingsUpdate(BaseModel):
    """Partial, like ProfileUpdate."""

    model_config = ConfigDict(extra="forbid")

    theme: Literal["dark", "light", "system"] = "dark"
    language: Literal["en", "hi"] = "en"
    hr_to_account: bool = False
    activity_to_account: bool = False
    water_target_glasses: Annotated[int, Field(ge=1, le=60)] | None = None
    saved_muscles: Annotated[list[Key], Field(max_length=200)] = []
    meal_plans: Annotated[PlanEdits, Field(max_length=50)] = {}
    saved_programs: Annotated[list[Key], Field(max_length=200)] = []
    program_days: Annotated[ProgramDays, Field(max_length=50)] = {}


class Me(BaseModel):
    id: uuid.UUID
    email: str
    email_verified: bool
    has_password: bool  # false: made with Google, until the person sets one (password reset)
    role: Role
    plan: Literal["free", "premium"]
    status: UserStatus
    profile: Profile
    goals: "Goals | None"  # null until PUT /v1/me/goals
    settings: Settings
    # When the server was last restored from an older backup; null: never. The phone keeps the last value it
    # saw: another one means the account may lack newer data, so the phone sends its own again.
    restored_at: datetime | None


class Goals(BaseModel):
    """The onboarding answers (onboarding.json `fields`), with its names."""

    model_config = ConfigDict(from_attributes=True)

    goal: Literal[GOALS]  # type: ignore[valid-type]
    experience: Literal[EXPERIENCE]  # type: ignore[valid-type]
    activity_level: Annotated[str, Field(min_length=1, max_length=32, pattern=r"^[a-z_]+$")] | None = None
    days_per_week: Annotated[int, Field(ge=1, le=7)]
    workout_minutes: Annotated[int, Field(ge=10, le=240)]
    equipment_preset: Literal[EQUIPMENT_PRESETS]  # type: ignore[valid-type]
    # Checked against the catalogue's equipment by the service.
    equipment_ids: Annotated[list[Key], Field(min_length=1, max_length=30)]
    diet_type: Literal[DIET_TYPES] | None = None  # type: ignore[valid-type]
    diet_modifiers: Annotated[list[Literal[DIET_MODIFIERS]], Field(max_length=len(DIET_MODIFIERS))] = []  # type: ignore[valid-type]


class ActiveProgram(BaseModel):
    """A catalogue program key, or null for none."""

    program_id: Key | None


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
