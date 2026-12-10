"""The `configuration` values (ARCHITECTURE §15): what the phone reads at start, the server-only settings, and
the admin's Config screen.

Each default and each rule (the limits' floors and ceilings, the text lengths, the version pattern) is in
admin_demo.json `app_config`, which the admin reads too, so no number is written twice. The rules are read at
startup and passed to validation as its context (`validate_python(…, context=rules)`)."""

import re
from typing import Annotated, Any

import regex
from pydantic import AfterValidator, BaseModel, ConfigDict, JsonValue, StringConstraints, ValidationInfo
from pydantic_core import PydanticCustomError

from app.core.errors import invalid_field
from app.core.messages import FieldError
from app.models.configuration import ConfigKey as ConfigKey  # the admin route types its path with it
from app.schemas.workouts import MAX_DURATION_S, MAX_EXERCISES, MAX_KG, MAX_REPS, MAX_SETS_PER_EXERCISE

Rules = dict[str, Any]  # admin_demo.json `app_config`


def rules_of(info: ValidationInfo) -> Rules:
    if not info.context:
        raise RuntimeError("configuration values are validated with the rules as context")
    rules: Rules = info.context
    return rules


def in_range(value: int, info: ValidationInfo, section: str) -> int:
    bounds = rules_of(info)["limits_ranges"][section][str(info.field_name)]
    if value < bounds["min"]:
        raise invalid_field(FieldError.TOO_SMALL, min=bounds["min"])
    if value > bounds["max"]:
        raise invalid_field(FieldError.TOO_LARGE, max=bounds["max"])
    return value


def at_most_chars(value: str, info: ValidationInfo, rule: str) -> str:
    max_chars = rules_of(info)[rule]
    if len(value) > max_chars:
        # pydantic's own type, so the error reads like any other length error (`too_long`, `{max}`).
        raise PydanticCustomError("string_too_long", "too long", {"max_length": max_chars})
    return value


def version(value: str, info: ValidationInfo) -> str:
    # ASCII: a bare \d would also take Arabic-Indic and other digits the phone can't compare.
    if not re.fullmatch(rules_of(info)["min_app_version_pattern"], value, re.ASCII):
        raise invalid_field(FieldError.FIELD_INVALID)
    return value


def maintenance_message(value: str, info: ValidationInfo) -> str:
    """`maintenance_message_forbidden_pattern` (admin_demo.json, the admin checks the same): C0 controls but
    the newline, DEL, C1 controls, bidi overrides and line/paragraph separators, which could hide or reorder
    text on the phone (NUL also breaks Postgres jsonb)."""
    value = at_most_chars(value, info, "maintenance_message_max_chars")
    if regex.search(rules_of(info)["maintenance_message_forbidden_pattern"], value):
        raise invalid_field(FieldError.FIELD_INVALID)
    return value


def client_name(value: str, info: ValidationInfo) -> str:
    """`client_name_pattern` (admin_demo.json): letters, marks (Hindi vowel signs), digits, space and a few
    marks of punctuation only, so no URL, domain or address inside our email and no format or separator
    characters. It uses `\\p{…}`, which the admin's `RegExp(…, "u")` and the `regex` package read the same
    way (the standard `re` has no `\\p`)."""
    value = at_most_chars(value, info, "client_name_max_chars")
    if not regex.fullmatch(rules_of(info)["client_name_pattern"], value):
        raise invalid_field(FieldError.FIELD_INVALID)
    return value


def workout_limit(value: int, info: ValidationInfo) -> int:
    return in_range(value, info, "workout")


def daily_limit(value: int, info: ValidationInfo) -> int:
    return in_range(value, info, "daily")


WorkoutLimit = Annotated[int, AfterValidator(workout_limit)]
DailyLimit = Annotated[int, AfterValidator(daily_limit)]


class WorkoutLimits(BaseModel):
    """What one workout may hold. The admin can only choose inside `limits_ranges.workout`, whose ceilings
    are at most the upload schema's (and the database CHECKs'). Lowering one makes workouts saved offline
    under the old limit fail with 422 (ARCHITECTURE §15)."""

    model_config = ConfigDict(extra="forbid")

    max_kg: WorkoutLimit
    max_reps: WorkoutLimit  # reps, or seconds for a timed set
    max_duration_s: WorkoutLimit  # workouts, imports and activity sessions
    max_exercises: WorkoutLimit
    max_sets_per_exercise: WorkoutLimit


class DailyLimits(BaseModel):
    """Per person in any 24 h (ARCHITECTURE §9). Server-only."""

    model_config = ConfigDict(extra="forbid")

    workouts: DailyLimit  # C1 + C2 writes (`sync_day`)
    health_uploads: DailyLimit  # C6 + C9 + activity syncs (`health_day`)
    new_activity_sessions: DailyLimit  # (`activity_sessions_day`)


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workout: WorkoutLimits
    daily: DailyLimits


# The upload schema's bounds, which a range may not pass (the database CHECKs hold the same numbers).
UPLOAD_CEILINGS = {
    "max_kg": MAX_KG,
    "max_reps": MAX_REPS,
    "max_duration_s": MAX_DURATION_S,
    "max_exercises": MAX_EXERCISES,
    "max_sets_per_exercise": MAX_SETS_PER_EXERCISE,
}


def check_rules(rules: Rules) -> None:
    """At startup: a workout range over the upload schema's bound would offer the admin a value that uploads
    still refuse."""
    for name, ceiling in UPLOAD_CEILINGS.items():
        if rules["limits_ranges"]["workout"][name]["max"] > ceiling:
            raise ValueError(
                f"admin_demo.json limits_ranges.workout.{name} goes past the upload bound {ceiling}"
            )


class PublicLimits(BaseModel):
    """The part of `limits` the phone reads, to check a workout before saving it."""

    workout: WorkoutLimits


class AppConfig(BaseModel):
    """What the phone reads at start (ARCHITECTURE §15). The phone decides what to show."""

    coach_enabled: bool
    form_check_enabled: bool
    maintenance_message: str
    min_app_version: str
    grievance_contact: str | None
    limits: PublicLimits


# A name the "new sign-in" email puts in its text (the HTML part also escapes it).
ClientName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1), AfterValidator(client_name)
]


class ClientNames(BaseModel):
    """`client_names` (server-only): what the sign-in email calls each client."""

    model_config = ConfigDict(extra="forbid")

    mobile: ClientName
    admin: ClientName


# Each key's value type. A key with no default in admin_demo.json is None until saved.
CONFIG_TYPES: dict[ConfigKey, Any] = {
    ConfigKey.COACH_ENABLED: bool,
    ConfigKey.FORM_CHECK_ENABLED: bool,
    ConfigKey.MAINTENANCE_MESSAGE: Annotated[str, AfterValidator(maintenance_message)],
    ConfigKey.MIN_APP_VERSION: Annotated[str, AfterValidator(version)],
    ConfigKey.GRIEVANCE_CONTACT: str | None,  # still open (DECISIONS D-11)
    ConfigKey.CATALOG_VERSION: int | None,
    ConfigKey.CLIENT_NAMES: ClientNames,
    ConfigKey.LIMITS: Limits,
}
# What PATCH /v1/admin/config/{key} may change: catalog_version is the seed's; grievance_contact waits for
# D-11.
EDITABLE_KEYS = frozenset(
    {
        ConfigKey.COACH_ENABLED,
        ConfigKey.FORM_CHECK_ENABLED,
        ConfigKey.MAINTENANCE_MESSAGE,
        ConfigKey.MIN_APP_VERSION,
        ConfigKey.CLIENT_NAMES,
        ConfigKey.LIMITS,
    }
)


class ConfigUpdate(BaseModel):
    """The whole new value of one key (for an object, every field)."""

    model_config = ConfigDict(extra="forbid")

    value: JsonValue


class ConfigValues(BaseModel):
    coach_enabled: bool
    form_check_enabled: bool
    maintenance_message: str
    min_app_version: str
    client_names: ClientNames
    limits: Limits


class Range(BaseModel):
    min: int
    max: int


class AdminConfig(BaseModel):
    """The admin's Config screen: the editable values in force, and the rules its form checks against (the
    same ones the server checks)."""

    values: ConfigValues
    limits_ranges: dict[str, dict[str, Range]]
    maintenance_message_max_chars: int
    client_name_max_chars: int
    client_name_pattern: str  # for JavaScript `new RegExp(pattern, "u")`
    maintenance_message_forbidden_pattern: str  # the same
    min_app_version_pattern: str
