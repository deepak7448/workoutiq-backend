"""Every error class produces the one body (ARCHITECTURE §12), with the request id."""

import uuid

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel, Field

from app.core.errors import AppError, field_path, install_error_handlers
from app.core.messages import ErrorCode
from app.middleware.request_id import RequestIdMiddleware
from app.middleware.security_headers import SecurityHeadersMiddleware

pytestmark = pytest.mark.unit


class Item(BaseModel):
    reps: int = Field(ge=0, le=3600)


def make_app() -> FastAPI:
    app = FastAPI()
    install_error_handlers(app)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(RequestIdMiddleware)

    @app.get("/app-error")
    async def app_error() -> None:
        raise AppError(ErrorCode.CONFLICT, details={"programs": ["full_body_3day"]})

    @app.get("/http-error")
    async def http_error() -> None:
        raise HTTPException(404)

    @app.get("/http-error/{status}")
    async def http_error_status(status: int) -> None:
        raise HTTPException(status)

    @app.get("/crash")
    async def crash() -> None:
        raise RuntimeError("SELECT secret FROM somewhere")

    @app.post("/items")
    async def items(body: list[Item]) -> None:
        return None

    return app


async def call(method: str, path: str, **kwargs: object) -> tuple[int, dict[str, object], dict[str, str]]:
    # raise_app_exceptions=False: see the 500 the client gets instead of the test re-raising the crash.
    transport = ASGITransport(app=make_app(), raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.request(method, path, **kwargs)  # type: ignore[arg-type]
    return response.status_code, response.json()["error"], dict(response.headers)


async def test_app_error_shape() -> None:
    status, error, headers = await call("GET", "/app-error")

    assert status == 409
    assert error == {
        "code": "conflict",
        "message_key": "errors.conflict",
        "params": {},
        "fields": {},
        "details": {"programs": ["full_body_3day"]},
        "request_id": headers["x-request-id"],
    }


async def test_http_exception_and_unknown_route() -> None:
    assert (await call("GET", "/http-error"))[1]["code"] == "not_found"
    assert (await call("GET", "/no-such-route"))[1]["code"] == "not_found"


@pytest.mark.parametrize(
    ("status", "code"), [(406, "bad_request"), (418, "bad_request"), (503, "server_error"), (409, "conflict")]
)
async def test_framework_status_without_a_code_keeps_its_status(status: int, code: str) -> None:
    got_status, error, _ = await call("GET", f"/http-error/{status}")

    assert (got_status, error["code"]) == (status, code)


async def test_validation_error_uses_admin_field_paths_and_copy_keys() -> None:
    status, error, _ = await call("POST", "/items", json=[{"reps": 1}, {"reps": 5000}])

    assert status == 422
    assert error["code"] == "validation_failed"
    assert error["fields"] == {"[1].reps": {"key": "errors.too_large", "params": {"max": 3600}}}


async def test_malformed_json_is_400() -> None:
    status, error, _ = await call(
        "POST", "/items", content=b"{not json", headers={"Content-Type": "application/json"}
    )

    assert status == 400
    assert error["code"] == "bad_request"


async def test_crash_is_500_without_details(capsys: pytest.CaptureFixture[str]) -> None:
    status, error, headers = await call("GET", "/crash")

    assert status == 500
    assert error["code"] == "server_error"
    assert "SELECT" not in str(error)
    assert "SELECT" not in capsys.readouterr().out  # nor in the log: the message can hold row values
    assert error["request_id"] == headers["x-request-id"]
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["cache-control"] == "no-store"


async def test_non_json_body_is_415() -> None:
    status, error, _ = await call("POST", "/items", content=b"reps=1", headers={"Content-Type": "text/plain"})

    assert status == 415
    assert error["code"] == "unsupported_media_type"


async def test_request_id_is_echoed_when_valid_and_replaced_when_not() -> None:
    valid = str(uuid.uuid4())

    _, error, headers = await call("GET", "/http-error", headers={"X-Request-ID": valid})
    _, _, replaced = await call("GET", "/http-error", headers={"X-Request-ID": "<script>"})

    assert error["request_id"] == headers["x-request-id"] == valid
    assert uuid.UUID(replaced["x-request-id"])


async def test_security_headers() -> None:
    _, _, headers = await call("GET", "/http-error")

    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert headers["content-security-policy"].startswith("default-src 'none'")
    assert headers["cache-control"] == "no-store"


def test_field_path() -> None:
    assert field_path(("body", "exercises", 0, "sets", 2, "reps")) == "exercises[0].sets[2].reps"
    assert field_path(("query", "limit")) == "limit"
    assert field_path(("body",)) == "body"
