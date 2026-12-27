import gzip
import uuid
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from email_validator import EmailNotValidError, validate_email
from pydantic import AfterValidator, BaseModel, Field, field_validator

from app.core.errors import invalid_field
from app.core.messages import FieldError
from app.core.permissions import StaffRole
from app.schemas.me import ADULT_AGE, AdultBirthDate, ConsentVersion, FullName, Me

PASSWORD_MIN = 8  # matches the app (PLAN.md v0.4 Register)
PASSWORD_MAX = 128  # Argon2 takes any length; the cap stops huge inputs
COMMON_PASSWORDS_FILE = Path(__file__).resolve().parents[1] / "core" / "data" / "common_passwords.txt.gz"
COMMON_PASSWORDS = frozenset(gzip.decompress(COMMON_PASSWORDS_FILE.read_bytes()).decode().split())


def normalize_email(value: str) -> str:
    try:
        address = validate_email(value, check_deliverability=False)
    except EmailNotValidError:
        raise invalid_field(FieldError.EMAIL_INVALID) from None
    return address.normalized.lower()


def check_new_password(value: str) -> str:
    if len(value) < PASSWORD_MIN:
        raise invalid_field(FieldError.PASSWORD_TOO_SHORT, min=PASSWORD_MIN)
    if len(value) > PASSWORD_MAX:
        raise invalid_field(FieldError.PASSWORD_TOO_LONG, max=PASSWORD_MAX)
    if value.lower() in COMMON_PASSWORDS:
        raise invalid_field(FieldError.PASSWORD_COMMON)
    return value


Email = Annotated[str, Field(max_length=254), AfterValidator(normalize_email)]
NewPassword = Annotated[str, AfterValidator(check_new_password)]
# Sign-in checks the stored hash only; the length cap still stops huge inputs.
Password = Annotated[str, Field(min_length=1, max_length=PASSWORD_MAX)]
# A PKCE secret and its SHA-256 (RFC 7636), base64url.
Verifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{43,128}$")]
Challenge = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{43}$")]
Code = Annotated[str, Field(pattern=r"^\d{6}$")]


class Accepted(BaseModel):
    terms: ConsentVersion
    privacy_notice: ConsentVersion


class SignUpTerms(BaseModel):
    """What everyone confirms before an account is made, with a password or with Google."""

    full_name: FullName | None = None
    date_of_birth: AdultBirthDate | None = None
    adult_confirmed: bool
    accepted: Accepted

    @field_validator("adult_confirmed")
    @classmethod
    def must_confirm_adult(cls, value: bool) -> bool:
        if not value:
            raise invalid_field(FieldError.AGE_UNDER_18, min=ADULT_AGE)
        return value


class SignUpDetails(SignUpTerms):
    """What the register screen collects. Register only checks it; verify-email stores it, so a sign-up made
    with someone else's email leaves none of its data or consent on their account."""

    password: NewPassword


class RegisterRequest(SignUpDetails):
    email: Email


class VerifyEmailRequest(SignUpDetails):
    email: Email
    code: Code


class EmailRequest(BaseModel):
    email: Email


class LoginRequest(BaseModel):
    email: Email
    password: Password


class GoogleProof(BaseModel):
    """What the app holds after Google's page: the one-time code from the link, and its own secret."""

    code: Annotated[str, Field(min_length=1, max_length=128)]
    verifier: Verifier


class GoogleSignInRequest(GoogleProof):
    sign_up: SignUpTerms | None = None  # only to make a new account


class RefreshRequest(BaseModel):
    # The admin sends its refresh token as the `wiq_rt` cookie instead.
    refresh_token: str | None = None


class ResetPasswordRequest(BaseModel):
    email: Email
    code: Code
    new_password: NewPassword


class ChangePasswordRequest(BaseModel):
    current_password: Password
    new_password: NewPassword


class ChangeEmailRequest(BaseModel):
    new_email: Email
    password: Password


class ConfirmEmailRequest(BaseModel):
    new_email: Email
    code: Code


class Tokens(BaseModel):
    access_token: str
    access_expires_in: int
    refresh_token: str
    token_type: Literal["Bearer"] = "Bearer"  # noqa: S105 (a scheme name, not a secret)
    # The sign-in's end, for the cookies' max-age and the admin's `Session`: not sent (API.md §3 `Tokens`).
    ends_at: datetime = Field(exclude=True)


class SignedIn(BaseModel):
    user: Me
    tokens: Tokens


class VerificationSent(BaseModel):
    verification: Literal["sent"] = "sent"


class AdminSession(BaseModel):
    """The admin's `Session` (workoutiq-admin src/shared/types/admin.ts)."""

    user_id: uuid.UUID
    email: str
    name: str
    role: StaffRole
    expires_at: datetime  # the sign-in's end: 7 days after login
