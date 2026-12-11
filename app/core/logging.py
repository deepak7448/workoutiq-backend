import hashlib
import hmac
import logging
import sys
from collections.abc import MutableMapping
from typing import Any

import structlog

# Never logged (ARCHITECTURE §13, sync_privacy.json logging.never). Code only ever logs ids and outcomes; this
# drops these keys anyway, at any depth, in case one slips into a log call.
REDACTED_KEYS = frozenset(
    {
        "password",
        "new_password",
        "current_password",
        "password_hash",
        "token",
        "access_token",
        "refresh_token",
        "id_token",
        "jti",
        "authorization",
        "cookie",
        "set-cookie",
        "csrf",
        "x-csrf-token",
        "secret",
        "pepper",
        "code",
        "code_hmac",
        "otp",
        "email",
        "body",
        # Store purchase proofs: each one lets anyone ask the store about the purchase (keys are compared
        # lowercased, so Google's purchaseToken is "purchasetoken").
        "purchase_token",
        "purchasetoken",
        "purchase_tokens",
        "signed_transaction",
        "signed_transactions",
        "signedpayload",
        "signed_payload",
    }
)


def without_secrets(values: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    for key in list(values):
        if key.lower() in REDACTED_KEYS:
            del values[key]
        else:
            drop_nested_secrets(values[key])
    return values


def drop_nested_secrets(value: Any) -> None:
    """Dicts at any depth, including dicts inside lists (e.g. a list of failed items)."""
    if isinstance(value, MutableMapping):
        without_secrets(value)
    elif isinstance(value, list):
        for item in value:
            drop_nested_secrets(item)


def drop_secrets(_: Any, __: str, event: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    return without_secrets(event)


def exception_type_only(_: Any, __: str, event: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    """For library lines (uvicorn's "Exception in ASGI application"): the exception's message can hold row
    values from a database error's DETAIL, so only its type is kept. Our own `unhandled_error` line has the
    stack."""
    exc_info = event.pop("exc_info", None)
    if isinstance(exc_info, tuple) and exc_info[0] is not None:
        event["error_type"] = exc_info[0].__name__
    return event


QUIET_LIBRARIES = ("groq", "httpcore", "httpx", "langchain", "langchain_core", "langchain_groq", "langsmith")

# One stdout handler for the standard-library loggers (uvicorn, arq, sqlalchemy), rendered by the same
# structlog chain, so their lines are JSON and pass the redaction too.
stdlib_handler = logging.StreamHandler(sys.stdout)


def configure_logging(level: str) -> None:
    """One JSON line per event on stdout (ARCHITECTURE §13)."""
    shared: list[Any] = [
        structlog.contextvars.merge_contextvars,
        drop_secrets,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", key="ts"),
    ]
    structlog.configure(
        processors=[*shared, structlog.processors.format_exc_info, structlog.processors.JSONRenderer()],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelNamesMapping()[level.upper()]),
        # Not cached, so tests that swap sys.stdout (capsys) see the real rendered lines; the cost is a few
        # microseconds per log call.
        cache_logger_on_first_use=False,
    )
    stdlib_handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=[*shared, exception_type_only], processor=structlog.processors.JSONRenderer()
        )
    )
    root = logging.getLogger()
    # Added, not replacing what is there, so test log capture keeps working.
    if stdlib_handler not in root.handlers:
        root.addHandler(stdlib_handler)
    root.setLevel(level.upper())
    # Uvicorn and the arq CLI install their own plain-text handlers before our code runs; send their lines
    # through ours.
    for name in ("uvicorn", "uvicorn.error", "arq"):
        logging.getLogger(name).handlers.clear()
        logging.getLogger(name).propagate = True
    # Our access_log middleware writes the one line per request; uvicorn's would add the raw path and query.
    logging.getLogger("uvicorn.access").disabled = True
    # Below WARNING these log outgoing URLs (which can carry an address or a token) and request bodies (a
    # coach prompt holds a person's goals and questions), whatever LOG_LEVEL is.
    for name in QUIET_LIBRARIES:
        logging.getLogger(name).setLevel(logging.WARNING)


def hash_for_logs(value: str, salt: str) -> str:
    """Logs carry a salted hash of a user id or email, never the value itself."""
    return hmac.new(salt.encode(), value.encode(), hashlib.sha256).hexdigest()[:16]


def email_key(email: str, salt: str) -> str:
    """Redis keys and logs carry this instead of an email address."""
    return hash_for_logs(email.lower(), salt)
