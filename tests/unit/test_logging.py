import json
import logging
import sys

import pytest
from botocore.exceptions import ClientError

from app.clients.storage import error_code
from app.core.logging import REDACTED_KEYS, configure_logging, drop_secrets, hash_for_logs, stdlib_handler

pytestmark = pytest.mark.unit


def test_secret_keys_are_dropped() -> None:
    event = {key: "secret-value" for key in REDACTED_KEYS} | {"event": "request", "status": 200}

    assert drop_secrets(None, "info", event) == {"event": "request", "status": 200}


def test_store_purchase_proofs_are_dropped_whatever_their_case() -> None:
    proofs = {"purchase_token": "t", "purchaseToken": "t", "signed_transactions": ["j"], "signedPayload": "j"}
    event = {"event": "store_notification", "body": proofs} | proofs

    assert drop_secrets(None, "info", event) == {"event": "store_notification"}


def test_hash_for_logs_is_salted_and_stable() -> None:
    assert hash_for_logs("user-1", "salt-a") == hash_for_logs("user-1", "salt-a")
    assert hash_for_logs("user-1", "salt-a") != hash_for_logs("user-1", "salt-b")
    assert "user-1" not in hash_for_logs("user-1", "salt-a")


def test_secret_keys_are_dropped_at_any_depth() -> None:
    event = {"event": "job", "args": {"params": {"code": "123456", "count": 1}, "Set-Cookie": "x"}}

    assert drop_secrets(None, "info", event) == {"event": "job", "args": {"params": {"count": 1}}}


def test_library_lines_are_json_without_exception_messages() -> None:
    configure_logging("INFO")
    try:
        raise ValueError("DETAIL: Key (email)=(asha@example.com) already exists")
    except ValueError:
        exc_info = sys.exc_info()
    record = logging.LogRecord(
        "uvicorn.error", logging.ERROR, __file__, 1, "Exception in ASGI app", (), exc_info
    )

    line = json.loads(stdlib_handler.format(record))

    assert line["event"] == "Exception in ASGI app"
    assert line["error_type"] == "ValueError"
    assert "asha" not in json.dumps(line)


def test_secret_keys_inside_lists_are_dropped() -> None:
    event = {"event": "batch", "items": [{"email": "a@example.com", "status": 422}, "plain"]}

    assert drop_secrets(None, "info", event) == {"event": "batch", "items": [{"status": 422}, "plain"]}


def test_a_storage_error_code_is_kept() -> None:
    """It says what to fix (AccessDenied, NoSuchBucket); a `code` field would be dropped."""
    exc = ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, "PutObject")
    event = {"event": "upload_not_stored", "error_type": "ClientError", "storage_error": error_code(exc)}

    assert drop_secrets(None, "warning", dict(event)) == event
