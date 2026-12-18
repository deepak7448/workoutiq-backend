"""Every error code and field key the API can send, with its status and master English wording.

The API body carries only the code (`message_key` = `errors.<code>`); the apps show their own copy. The text
here is the source content-curator copies into `fitzone-design/data/copy_*.json`, and `make messages`
writes it to docs/messages.md. `{name}` placeholders are filled from the error's `params`.
tests/unit/test_messages.py fails on a member nothing uses, a code written as a plain string, or a
mismatch with API.md §2.
"""

from dataclasses import dataclass
from enum import StrEnum


class ErrorCode(StrEnum):
    BAD_REQUEST = "bad_request"
    UNAUTHENTICATED = "unauthenticated"
    TOKEN_EXPIRED = "token_expired"
    TOKEN_REUSED = "token_reused"
    SESSION_REPLACED = "session_replaced"
    INVALID_CREDENTIALS = "invalid_credentials"
    FORBIDDEN = "forbidden"
    ACCOUNT_SUSPENDED = "account_suspended"
    CSRF_FAILED = "csrf_failed"
    PREMIUM_REQUIRED = "premium_required"
    NOT_FOUND = "not_found"
    METHOD_NOT_ALLOWED = "method_not_allowed"
    CONFLICT = "conflict"
    PAYLOAD_TOO_LARGE = "payload_too_large"
    UNSUPPORTED_MEDIA_TYPE = "unsupported_media_type"
    VALIDATION_FAILED = "validation_failed"
    CODE_INVALID = "code_invalid"
    NOT_STAFF = "not_staff"
    GOOGLE_SIGN_IN_FAILED = "google_sign_in_failed"
    GOOGLE_EMAIL_UNSUPPORTED = "google_email_unsupported"
    GOOGLE_OTHER_ACCOUNT = "google_other_account"
    SIGN_UP_NEEDED = "sign_up_needed"
    CLIENT_UUID_MISMATCH = "client_uuid_mismatch"
    WORKOUT_NOT_SYNCED = "workout_not_synced"
    IDEMPOTENCY_KEY_REUSED = "idempotency_key_reused"
    PHOTO_LIMIT_REACHED = "photo_limit_reached"
    HR_SYNC_OFF = "hr_sync_off"
    ACTIVITY_SYNC_OFF = "activity_sync_off"
    NOT_GRANTED = "not_granted"
    OUT_OF_RANGE = "out_of_range"
    FILE_TYPE_NOT_ALLOWED = "file_type_not_allowed"
    FILE_TOO_LARGE = "file_too_large"
    FILE_UNREADABLE = "file_unreadable"
    FILE_HAS_HIDDEN_CONTENT = "file_has_hidden_content"
    UPLOAD_FAILED = "upload_failed"
    IMAGE_TOO_SMALL = "image_too_small"
    VIDEO_TOO_LONG = "video_too_long"
    RATE_LIMITED = "rate_limited"
    COACH_DAILY_LIMIT = "coach_daily_limit"
    SERVER_ERROR = "server_error"
    UNAVAILABLE = "unavailable"
    COACH_DISABLED = "coach_disabled"
    COACH_QUOTA_REACHED = "coach_quota_reached"
    PURCHASE_INVALID = "purchase_invalid"
    PURCHASE_LINKED_ELSEWHERE = "purchase_linked_elsewhere"
    STORE_UNAVAILABLE = "store_unavailable"
    VIDEO_UPLOADS_OFF = "video_uploads_off"


@dataclass(frozen=True)
class ErrorInfo:
    status: int
    text: str


ERRORS: dict[ErrorCode, ErrorInfo] = {
    ErrorCode.BAD_REQUEST: ErrorInfo(400, "The request couldn't be read."),
    ErrorCode.UNAUTHENTICATED: ErrorInfo(401, "Please sign in."),
    ErrorCode.TOKEN_EXPIRED: ErrorInfo(401, "Your session has expired. Please sign in again."),
    ErrorCode.TOKEN_REUSED: ErrorInfo(401, "For your security you've been signed out. Please sign in again."),
    ErrorCode.SESSION_REPLACED: ErrorInfo(
        401, "You were signed out because your account was signed in on another device."
    ),
    ErrorCode.INVALID_CREDENTIALS: ErrorInfo(401, "Wrong email or password."),
    ErrorCode.FORBIDDEN: ErrorInfo(403, "You don't have permission to do this."),
    ErrorCode.ACCOUNT_SUSPENDED: ErrorInfo(403, "This account is suspended. Contact support."),
    ErrorCode.CSRF_FAILED: ErrorInfo(403, "Your session check failed. Reload the page and try again."),
    ErrorCode.PREMIUM_REQUIRED: ErrorInfo(403, "This is part of Premium."),
    ErrorCode.NOT_FOUND: ErrorInfo(404, "Not found."),
    ErrorCode.METHOD_NOT_ALLOWED: ErrorInfo(405, "This action isn't allowed here."),
    ErrorCode.CONFLICT: ErrorInfo(409, "This can't be done right now."),
    ErrorCode.PAYLOAD_TOO_LARGE: ErrorInfo(413, "That's too much to send at once."),
    ErrorCode.UNSUPPORTED_MEDIA_TYPE: ErrorInfo(415, "The request must be sent as JSON."),
    ErrorCode.VALIDATION_FAILED: ErrorInfo(422, "Some fields need fixing."),
    ErrorCode.CODE_INVALID: ErrorInfo(422, "That code is wrong or has expired. Request a new one."),
    ErrorCode.NOT_STAFF: ErrorInfo(422, "This account doesn't have admin access."),
    ErrorCode.GOOGLE_SIGN_IN_FAILED: ErrorInfo(
        422, "Google couldn't confirm it's you. Check your connection and try again."
    ),
    ErrorCode.GOOGLE_EMAIL_UNSUPPORTED: ErrorInfo(
        422, "This Google account uses an email that isn't Gmail. Use that email and a password instead."
    ),
    ErrorCode.GOOGLE_OTHER_ACCOUNT: ErrorInfo(
        422, "That's a different Google account. Choose the one you log in with."
    ),
    ErrorCode.SIGN_UP_NEEDED: ErrorInfo(
        422, "Confirm that you're 18 or older and agree to the terms to create your account."
    ),
    ErrorCode.CLIENT_UUID_MISMATCH: ErrorInfo(422, "This workout couldn't be saved to your account."),
    ErrorCode.WORKOUT_NOT_SYNCED: ErrorInfo(422, "This workout couldn't be saved to your account."),
    ErrorCode.IDEMPOTENCY_KEY_REUSED: ErrorInfo(422, "This couldn't be saved. Please try again."),
    ErrorCode.HR_SYNC_OFF: ErrorInfo(
        422, "Heart rate isn't saved to your account while that setting is off."
    ),
    ErrorCode.ACTIVITY_SYNC_OFF: ErrorInfo(
        422, "Activity isn't saved to your account while that setting is off."
    ),
    ErrorCode.PHOTO_LIMIT_REACHED: ErrorInfo(
        422, "You have kept the most progress photos an account can hold. Delete some to add more."
    ),
    # The next two are only inside a 200 activity sync answer's `rejected` list, one per row; never a status.
    ErrorCode.NOT_GRANTED: ErrorInfo(422, "The health app didn't allow workoutIQ to read this."),
    ErrorCode.OUT_OF_RANGE: ErrorInfo(422, "This value is outside what one day or session can hold."),
    # Upload check results: only an `Upload`'s `reason` (GET /v1/uploads/{id}); never a response status.
    ErrorCode.FILE_TYPE_NOT_ALLOWED: ErrorInfo(
        422, "This file type isn't allowed. Use a JPEG, PNG or WebP photo."
    ),
    ErrorCode.FILE_TOO_LARGE: ErrorInfo(422, "This file is too large."),
    ErrorCode.FILE_UNREADABLE: ErrorInfo(422, "This file couldn't be read. Try another photo."),
    ErrorCode.FILE_HAS_HIDDEN_CONTENT: ErrorInfo(422, "This file can't be used. Try another photo."),
    ErrorCode.UPLOAD_FAILED: ErrorInfo(503, "We couldn't check this photo. Please upload it again."),
    # Admin uploads (phase 9), also only an `Upload`'s `reason`.
    ErrorCode.IMAGE_TOO_SMALL: ErrorInfo(422, "This image is too small."),
    ErrorCode.VIDEO_TOO_LONG: ErrorInfo(422, "This video is too long."),
    ErrorCode.RATE_LIMITED: ErrorInfo(429, "Too many tries. Wait {retry_after_s} seconds and try again."),
    ErrorCode.COACH_DAILY_LIMIT: ErrorInfo(
        429, "You've used today's {daily_limit} coach messages. You can ask again tomorrow."
    ),
    ErrorCode.SERVER_ERROR: ErrorInfo(500, "Something went wrong on our side. Please try again."),
    ErrorCode.UNAVAILABLE: ErrorInfo(503, "We can't be reached right now. Please try again in a moment."),
    ErrorCode.COACH_DISABLED: ErrorInfo(503, "The coach is unavailable right now."),
    ErrorCode.COACH_QUOTA_REACHED: ErrorInfo(503, "The coach is unavailable until next month."),
    ErrorCode.PURCHASE_INVALID: ErrorInfo(
        422, "The store couldn't confirm this purchase. You haven't been given Premium."
    ),
    ErrorCode.PURCHASE_LINKED_ELSEWHERE: ErrorInfo(
        409, "This purchase belongs to another workoutIQ account. Sign in to that account to use it."
    ),
    ErrorCode.STORE_UNAVAILABLE: ErrorInfo(
        503, "We can't check purchases with the store right now. Please try again in a moment."
    ),
    # Admin only: this server checks no videos (jobs inside the API and no video encoder, ARCHITECTURE §10.2).
    ErrorCode.VIDEO_UPLOADS_OFF: ErrorInfo(503, "Video uploads are off on this server."),
}


class FieldError(StrEnum):
    """`fields[path].key` = `errors.<value>`."""

    FIELD_REQUIRED = "field_required"
    FIELD_INVALID = "field_invalid"
    TOO_SHORT = "too_short"
    TOO_LONG = "too_long"
    TOO_SMALL = "too_small"
    TOO_LARGE = "too_large"
    EMAIL_INVALID = "email_invalid"
    PASSWORD_TOO_SHORT = "password_too_short"
    PASSWORD_TOO_LONG = "password_too_long"
    PASSWORD_COMMON = "password_common"
    PASSWORD_WRONG = "password_wrong"
    AGE_UNDER_18 = "age_under_18"
    ALREADY_USED = "already_used"


FIELD_TEXT: dict[FieldError, str] = {
    FieldError.FIELD_REQUIRED: "Required.",
    FieldError.FIELD_INVALID: "This value isn't valid.",
    FieldError.TOO_SHORT: "Use at least {min} characters.",
    FieldError.TOO_LONG: "Use at most {max} characters.",
    FieldError.TOO_SMALL: "Must be at least {min}.",
    FieldError.TOO_LARGE: "Must be at most {max}.",
    FieldError.EMAIL_INVALID: "Enter a valid email address.",
    FieldError.PASSWORD_TOO_SHORT: "Use at least {min} characters.",
    FieldError.PASSWORD_TOO_LONG: "Use at most {max} characters.",
    FieldError.PASSWORD_COMMON: "This password is too common. Choose another one.",
    FieldError.PASSWORD_WRONG: "That password didn't work. Check it, then try again.",
    FieldError.AGE_UNDER_18: "You must be {min} or older to use workoutIQ.",
    FieldError.ALREADY_USED: "This is already used. Choose another one.",
}
