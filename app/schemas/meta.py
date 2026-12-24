"""The `configuration` values (ARCHITECTURE §15): what the phone reads at start, the server-only settings, and
the admin's Config screen.

Each default and each rule (the limits' floors and ceilings, the text lengths, the patterns) is defined once,
here (user decision 2026-12-10). The admin gets the rules from `GET /v1/admin/config`; admin_demo.json
`app_config` repeats them only for the admin's demo mode, and a test keeps the two equal. The rules are passed
to validation as its context (`validate_python(…, context=rules)`)."""

import re
from typing import Annotated, Any

import regex
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    ValidationInfo,
)
from pydantic_core import PydanticCustomError

from app.core.errors import invalid_field
from app.core.messages import FieldError
from app.models.configuration import ConfigKey as ConfigKey  # the admin route types its path with it
from app.schemas.auth import Email
from app.schemas.me import FullName
from app.schemas.progress import ProgressRange
from app.schemas.uploads import (
    ADMIN_IMAGE_MAX_MB,
    ADMIN_IMAGE_MIN_PX,
    MAX_PHOTO_BYTES,
    MB,
    VIDEO_MAX_MB,
    VIDEO_MAX_S,
)
from app.schemas.workouts import MAX_DURATION_S, MAX_EXERCISES, MAX_KG, MAX_REPS, MAX_SETS_PER_EXERCISE

Rules = dict[str, Any]  # CONFIG_RULES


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
    """`maintenance_message_forbidden_pattern` (the admin checks the same): C0 controls but
    the newline, DEL, C1 controls, bidi overrides and line/paragraph separators, which could hide or reorder
    text on the phone (NUL also breaks Postgres jsonb)."""
    value = at_most_chars(value, info, "maintenance_message_max_chars")
    if regex.search(rules_of(info)["maintenance_message_forbidden_pattern"], value):
        raise invalid_field(FieldError.FIELD_INVALID)
    return value


def client_name(value: str, info: ValidationInfo) -> str:
    """`client_name_pattern`: letters, marks (vowel signs in Indian names), digits, space and a few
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


def image_setting(value: int, info: ValidationInfo) -> int:
    return in_range(value, info, "image_sizes")


def plan_limit(value: int, info: ValidationInfo) -> int:
    return in_range(value, info, "plans")


def upload_limit(value: int, info: ValidationInfo) -> int:
    return in_range(value, info, "uploads")


def coach_limit(value: int, info: ValidationInfo) -> int:
    return in_range(value, info, "coach")


def retention_period(value: int, info: ValidationInfo) -> int:
    return in_range(value, info, "retention")


def own_items_limit(value: int, info: ValidationInfo) -> int:
    return in_range(value, info, "own_items")


# Zero-width spaces and joiners and the direction marks: invisible, so they could hide or split a word. Not in
# the maintenance pattern, which the admin mirrors and Indian scripts may need (the joiners shape conjuncts).
INVISIBLE = re.compile("[\u200b-\u200f]")


def one_plain_line(value: str, info: ValidationInfo) -> str:
    """No line breaks, none of the hidden characters a maintenance message refuses and no invisible ones:
    the phone shows it as one line of the privacy screen."""
    forbidden = rules_of(info)["maintenance_message_forbidden_pattern"]
    if "\n" in value or regex.search(forbidden, value) or INVISIBLE.search(value):
        raise invalid_field(FieldError.FIELD_INVALID)
    return value


def plain_name(value: str) -> str:
    """A person's name only: no markup and no link, which a screen or an email could turn into one."""
    if "<" in value or ">" in value or "://" in value:
        raise invalid_field(FieldError.FIELD_INVALID)
    return value


def no_repeats(values: list[str]) -> list[str]:
    if len(set(values)) != len(values):
        raise invalid_field(FieldError.FIELD_INVALID)
    return values


def few_accounts(values: list[str], info: ValidationInfo) -> list[str]:
    max_accounts = rules_of(info)["sandbox_purchase_accounts_max"]
    if len(values) > max_accounts:
        raise invalid_field(FieldError.FIELD_INVALID, max=max_accounts)
    return no_repeats(values)


def thumb_side(value: int, info: ValidationInfo) -> int:
    value = image_setting(value, info)
    photo_max_side = info.data.get("photo_max_side")  # absent when it failed its own check
    if photo_max_side is not None and value >= photo_max_side:
        raise invalid_field(FieldError.TOO_LARGE, max=photo_max_side - 1)
    return value


# A user id as the admin shows it (lowercase, with hyphens), so it compares equal to str(user.id).
USER_ID_PATTERN = "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
UserId = Annotated[str, StringConstraints(pattern=USER_ID_PATTERN)]
SandboxAccounts = Annotated[list[UserId], AfterValidator(few_accounts)]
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
    new_meals: DailyLimit  # food log entries (`food_day`)
    new_photos: DailyLimit  # progress photo upload starts (`photo_day`); avatars don't count


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workout: WorkoutLimits
    daily: DailyLimits


class ImageSizes(BaseModel):
    """`image_sizes` (server-only), in px: the longest side the worker stores. A change applies to new uploads
    only; stored images keep their size."""

    model_config = ConfigDict(extra="forbid")

    photo_max_side: Annotated[int, AfterValidator(image_setting)]  # progress photos
    thumb_side: Annotated[int, AfterValidator(thumb_side)]  # their thumbnails; below photo_max_side
    avatar_side: Annotated[int, AfterValidator(image_setting)]
    webp_quality: Annotated[int, AfterValidator(image_setting)]  # of every stored WebP


class Plans(BaseModel):
    """`plans` (public; DECISIONS D-19, D-24): what the free plan gets. Premium has no limit."""

    model_config = ConfigDict(extra="forbid")

    # Off: premium programs, routines and progress are open to everyone. The AI coach is always Premium.
    limits_enabled: bool
    free_routines: Annotated[int, AfterValidator(plan_limit)]  # custom routines kept
    # `/v1/progress?range=` values the free plan may read; the others (and the strength series) are Premium.
    # Measurement and record history is never limited.
    free_progress_ranges: Annotated[list[ProgressRange], Field(min_length=1), AfterValidator(no_repeats)]


UploadLimit = Annotated[int, AfterValidator(upload_limit)]


class Uploads(BaseModel):
    """`uploads`: checked when an image is received, or a staged upload starts and again by the
    worker. The D-14 ceilings in app/schemas/uploads.py stay the hard bounds (the ranges end there)."""

    model_config = ConfigDict(extra="forbid")

    photo_max_mb: UploadLimit
    max_photos_total: UploadLimit  # progress photos kept per person
    # Admin exercise media (DECISIONS D-14, 2026-12-11).
    image_max_mb: UploadLimit
    image_min_px: UploadLimit  # the image's shorter side
    video_max_mb: UploadLimit
    video_max_s: UploadLimit


CoachLimit = Annotated[int, AfterValidator(coach_limit)]


class CoachLimits(BaseModel):
    """`coach` (server-only; DECISIONS D-2): what the AI coach may cost. Days and months are UTC."""

    model_config = ConfigDict(extra="forbid")

    daily_messages: CoachLimit  # model answers per person per day (fixed safety replies don't count)
    # Fixed replies (self_harm, red_flag, safety) stored per person per day; past it they stream unsaved.
    fixed_replies_per_day: CoachLimit
    max_output_tokens: CoachLimit  # the longest answer
    monthly_budget_inr: CoachLimit  # for everyone together; at it, 503 `coach_quota_reached` until next month
    # Rupees per million tokens, so each answer's cost can be counted against the budget.
    price_per_mtok_in_inr: CoachLimit
    price_per_mtok_out_inr: CoachLimit


RetentionPeriod = Annotated[int, AfterValidator(retention_period)]


class Retention(BaseModel):
    """`retention` (server-only; DECISIONS D-9, decided 2026-12-12): how long the nightly `purge_expired`
    keeps what it removes. Backups and app logs are the host's (phase 11), not here."""

    model_config = ConfigDict(extra="forbid")

    # Staff actions. Months, as the database's own floor is "2 years" (migration 0001's trigger refuses to
    # delete a younger row), so a longer setting is allowed and a shorter one can't exist.
    audit_log_months: RetentionPeriod
    store_events_months: RetentionPeriod  # store webhook notifications
    export_file_hours: RetentionPeriod  # a data export's file and its links (the bucket keeps exports 1 day)
    export_row_days: RetentionPeriod  # the export's row (its status) after that
    staging_upload_hours: RetentionPeriod  # upload rows and staging files (the bucket keeps staging 1 day)
    refresh_token_days: RetentionPeriod  # after the sign-in ended
    email_code_days: RetentionPeriod  # after the code expired


OwnItemsLimit = Annotated[int, AfterValidator(own_items_limit)]


class OwnItems(BaseModel):
    """`own_items` (server-only, 2026-12-24): how many of their own foods and exercises a person may keep
    (deleted ones a log still names don't count). Lowering it deletes nothing: people over it keep theirs
    and can still edit them; only new ones are refused."""

    model_config = ConfigDict(extra="forbid")

    max_foods: OwnItemsLimit
    max_exercises: OwnItemsLimit


class GrievanceContact(BaseModel):
    """`grievance_contact` (DECISIONS D-11, decided 2026-12-12): who answers privacy requests, shown on the
    phone's privacy screen, and the breach-response contact (server and admin only). Empty until the admin
    sets it; production refuses to start while it is."""

    model_config = ConfigDict(extra="forbid")

    officer_name: Annotated[FullName, AfterValidator(one_plain_line), AfterValidator(plain_name)]
    email: Email
    # The notice the phone shows; consents record the one accepted. Plain ASCII, so nothing can hide in it.
    privacy_notice_version: Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,20}$")]
    breach_contact_email: Email


class PublicGrievanceContact(BaseModel):
    """The part the phone shows."""

    officer_name: str
    email: str
    privacy_notice_version: str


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
                f"CONFIG_RULES limits_ranges.workout.{name} goes past the upload bound {ceiling}"
            )


class PublicLimits(BaseModel):
    """The part of `limits` the phone reads, to check a workout before saving it."""

    workout: WorkoutLimits


class PublicUploads(BaseModel):
    """The photo limits the phone shows before uploading."""

    photo_max_mb: int
    max_photos_total: int
    new_photos: int  # per person in any 24 h


class AppConfig(BaseModel):
    """What the phone reads at start (ARCHITECTURE §15). The phone decides what to show."""

    coach_enabled: bool
    form_check_enabled: bool
    google_login: bool  # set up on this server: the app shows "Continue with Google"
    maintenance_message: str
    min_app_version: str
    grievance_contact: PublicGrievanceContact | None  # null: not set yet (production won't start then)
    limits: PublicLimits
    plans: Plans  # so the phone can show "3 of 3" and lock the Premium ranges while `limits_enabled`
    uploads: PublicUploads


# A name the "new sign-in" email puts in its text (the HTML part also escapes it).
ClientName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1), AfterValidator(client_name)
]


class ClientNames(BaseModel):
    """`client_names` (server-only): what the sign-in email calls each client."""

    model_config = ConfigDict(extra="forbid")

    mobile: ClientName
    admin: ClientName


# Each key's value type.
CONFIG_TYPES: dict[ConfigKey, Any] = {
    ConfigKey.COACH_ENABLED: bool,
    ConfigKey.FORM_CHECK_ENABLED: bool,
    ConfigKey.MAINTENANCE_MESSAGE: Annotated[str, AfterValidator(maintenance_message)],
    ConfigKey.MIN_APP_VERSION: Annotated[str, AfterValidator(version)],
    ConfigKey.GRIEVANCE_CONTACT: GrievanceContact | None,
    ConfigKey.CATALOG_VERSION: int,
    ConfigKey.CLIENT_NAMES: ClientNames,
    ConfigKey.LIMITS: Limits,
    ConfigKey.IMAGE_SIZES: ImageSizes,
    ConfigKey.PLANS: Plans,
    ConfigKey.UPLOADS: Uploads,
    ConfigKey.COACH: CoachLimits,
    ConfigKey.SANDBOX_PURCHASE_ACCOUNTS: SandboxAccounts,
    ConfigKey.RETENTION: Retention,
    ConfigKey.OWN_ITEMS: OwnItems,
}
# Each key's default, as JSON: seeded as its row (services/meta.py ensure_config_defaults) and used when a row
# is missing or invalid. The defaults must pass CONFIG_RULES (checked at startup).
CONFIG_DEFAULTS: dict[ConfigKey, JsonValue] = {
    ConfigKey.COACH_ENABLED: True,
    ConfigKey.FORM_CHECK_ENABLED: True,
    ConfigKey.MAINTENANCE_MESSAGE: "",
    ConfigKey.MIN_APP_VERSION: "0.1.0",  # the app's own version until the first store release (pubspec 0.1.0)
    ConfigKey.GRIEVANCE_CONTACT: None,
    ConfigKey.CATALOG_VERSION: 0,  # 0 = the catalogue was never seeded; the seed counts up from here
    ConfigKey.CLIENT_NAMES: {"mobile": "the app", "admin": "the admin site"},
    ConfigKey.LIMITS: {
        "workout": {
            "max_kg": 1000,
            "max_reps": 3600,
            "max_duration_s": 86400,
            "max_exercises": 60,
            "max_sets_per_exercise": 100,
        },
        "daily": {
            "workouts": 100,
            "health_uploads": 500,
            "new_activity_sessions": 1000,
            "new_meals": 200,
            "new_photos": 20,
        },
    },
    ConfigKey.IMAGE_SIZES: {
        "photo_max_side": 2048,
        "thumb_side": 400,
        "avatar_side": 512,
        "webp_quality": 85,
    },
    # Off until people can buy Premium (DECISIONS D-24).
    ConfigKey.PLANS: {
        "limits_enabled": False,
        "free_routines": 3,
        "free_progress_ranges": ["week", "month"],
    },
    ConfigKey.UPLOADS: {
        "photo_max_mb": MAX_PHOTO_BYTES // MB,
        "max_photos_total": 1000,
        "image_max_mb": ADMIN_IMAGE_MAX_MB,
        "image_min_px": ADMIN_IMAGE_MIN_PX,
        "video_max_mb": VIDEO_MAX_MB,
        "video_max_s": VIDEO_MAX_S,
    },
    # D-2: 30 answers a day, 800 tokens each, ₹5,000 a month. The two prices are PLACEHOLDERS for the user to
    # set from the provider's price list for AI_MODEL (above Groq's larger models, so the budget errs safe).
    ConfigKey.COACH: {
        "daily_messages": 30,
        "fixed_replies_per_day": 50,
        "max_output_tokens": 800,
        "monthly_budget_inr": 5000,
        "price_per_mtok_in_inr": 60,
        "price_per_mtok_out_inr": 80,
    },
    # Empty: on the live server no store test purchase gives Premium until the admin lists the account
    # (the App Review account, testers).
    ConfigKey.SANDBOX_PURCHASE_ACCOUNTS: [],
    # DECISIONS D-9 (user, 2026-12-12) and DATA_MODEL §16.
    ConfigKey.RETENTION: {
        "audit_log_months": 24,
        "store_events_months": 24,
        "export_file_hours": 24,
        "export_row_days": 30,
        "staging_upload_hours": 24,
        "refresh_token_days": 7,
        "email_code_days": 1,
    },
    # The user's numbers (2026-12-24): far more than anyone adds by hand.
    ConfigKey.OWN_ITEMS: {"max_foods": 200, "max_exercises": 100},
}
# What the admin may choose, checked by the server and shown to the admin's form.
CONFIG_RULES: Rules = {
    "maintenance_message_max_chars": 160,
    "maintenance_message_forbidden_pattern": (
        "[\\x00-\\x09\\x0b-\\x1f\\x7f-\\x9f\\u2028\\u2029\\u202a-\\u202e\\u2066-\\u2069]"
    ),
    "min_app_version_pattern": "^[0-9]{1,4}\\.[0-9]{1,4}\\.[0-9]{1,4}$",
    "client_name_max_chars": 40,
    "client_name_pattern": "^[\\p{L}\\p{M}\\p{N} ()'\u2019-]+$",
    # Test accounts are a handful (App Review, a few testers); a long list would hand out free Premium.
    "sandbox_purchase_accounts_max": 50,
    "limits_ranges": {
        "workout": {
            "max_kg": {"min": 100, "max": 1000},
            "max_reps": {"min": 600, "max": 3600},
            "max_duration_s": {"min": 3600, "max": 86400},
            "max_exercises": {"min": 10, "max": 60},
            "max_sets_per_exercise": {"min": 10, "max": 100},
        },
        "daily": {
            "workouts": {"min": 10, "max": 100},
            "health_uploads": {"min": 50, "max": 1000},
            "new_activity_sessions": {"min": 100, "max": 2000},
            "new_meals": {"min": 40, "max": 400},
            "new_photos": {"min": 5, "max": 40},
        },
        # 2048 is the user's ceiling for stored photos (DECISIONS D-14).
        "image_sizes": {
            "photo_max_side": {"min": 1024, "max": 2048},
            "thumb_side": {"min": 200, "max": 800},
            "avatar_side": {"min": 256, "max": 1024},
            "webp_quality": {"min": 60, "max": 95},
        },
        "plans": {
            "free_routines": {"min": 1, "max": 20},
        },
        # The ceilings are the user's (DECISIONS D-14): 5 MB photos in; admin images 5 MB and at least
        # 600 px (so that one may only go up); videos 100 MB and 60 s.
        "uploads": {
            "photo_max_mb": {"min": 1, "max": MAX_PHOTO_BYTES // MB},
            "max_photos_total": {"min": 100, "max": 2000},
            "image_max_mb": {"min": 1, "max": ADMIN_IMAGE_MAX_MB},
            "image_min_px": {"min": ADMIN_IMAGE_MIN_PX, "max": 1200},
            "video_max_mb": {"min": 10, "max": VIDEO_MAX_MB},
            "video_max_s": {"min": 10, "max": VIDEO_MAX_S},
        },
        # A bad or stolen admin session can raise the spend at most to these ceilings.
        "coach": {
            "daily_messages": {"min": 1, "max": 100},
            "fixed_replies_per_day": {"min": 10, "max": 200},
            "max_output_tokens": {"min": 200, "max": 2000},
            "monthly_budget_inr": {"min": 100, "max": 50000},
            "price_per_mtok_in_inr": {"min": 1, "max": 5000},
            "price_per_mtok_out_inr": {"min": 1, "max": 5000},
        },
        # The audit log can't go under the database's 2-year floor; the bucket's lifecycle rules delete
        # exports and staging files after a day whatever is set here, so those stop at 24 h.
        "retention": {
            "audit_log_months": {"min": 24, "max": 120},
            "store_events_months": {"min": 12, "max": 120},
            "export_file_hours": {"min": 1, "max": 24},
            "export_row_days": {"min": 7, "max": 365},
            "staging_upload_hours": {"min": 1, "max": 24},
            "refresh_token_days": {"min": 1, "max": 30},
            "email_code_days": {"min": 1, "max": 30},
        },
        "own_items": {
            "max_foods": {"min": 10, "max": 1000},
            "max_exercises": {"min": 10, "max": 500},
        },
    },
}
# What PATCH /v1/admin/config/{key} may change: catalog_version is the seed's.
EDITABLE_KEYS = frozenset(
    {
        ConfigKey.COACH_ENABLED,
        ConfigKey.FORM_CHECK_ENABLED,
        ConfigKey.MAINTENANCE_MESSAGE,
        ConfigKey.MIN_APP_VERSION,
        ConfigKey.CLIENT_NAMES,
        ConfigKey.LIMITS,
        ConfigKey.IMAGE_SIZES,
        ConfigKey.PLANS,
        ConfigKey.UPLOADS,
        ConfigKey.COACH,
        ConfigKey.SANDBOX_PURCHASE_ACCOUNTS,
        ConfigKey.GRIEVANCE_CONTACT,
        ConfigKey.RETENTION,
        ConfigKey.OWN_ITEMS,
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
    image_sizes: ImageSizes
    plans: Plans
    uploads: Uploads
    coach: CoachLimits
    sandbox_purchase_accounts: list[str]
    grievance_contact: GrievanceContact | None
    retention: Retention
    own_items: OwnItems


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
    sandbox_purchase_accounts_max: int
