"""scripts/upload_exercise_videos.py against a fake server (httpx MockTransport), never the network."""

import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.api.deps import ACCESS_COOKIE, CSRF_COOKIE, CSRF_HEADER, REFRESH_COOKIE
from scripts.upload_exercise_videos import run

pytestmark = pytest.mark.unit

EMAIL = "tester@example.com"
PASSWORD = "fake-test-only-password"
STORAGE_URL = "https://storage.example.test/bucket/key"


class FakeServer:
    """Just enough of the admin API: sign-in cookies + CSRF, a two-page media list, and the video upload flow.
    `rejects` maps an exercise id to the reason its upload is refused."""

    def __init__(self, video_status: dict[str, str], rejects: dict[str, str] | None = None) -> None:
        self.video_status = video_status
        self.rejects = rejects or {}
        self.uploads: dict[str, str] = {}  # upload id → exercise id
        self.access = "access-1"
        self.csrf = "csrf-1"
        self.signed_out = False
        self.expire_access_once = False
        self.rate_limit_once = False
        self.media_forbidden = False
        self.storage_requests: list[httpx.Request] = []
        self.calls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "storage.example.test":
            self.storage_requests.append(request)
            return httpx.Response(200)
        path = request.url.path.removeprefix("/api/v1")
        self.calls.append(f"{request.method} {path}")
        if path == "/auth/admin/login":
            return self.login(request)
        if path == "/auth/refresh":
            self.check_csrf(request)
            assert request.headers["Cookie"].count(f"{REFRESH_COOKIE}=refresh") == 1
            self.access, self.csrf = "access-2", "csrf-2"
            return httpx.Response(204, headers=self.session_cookies())
        if request.headers.get("Cookie", "").find(f"{ACCESS_COOKIE}={self.access}") < 0:
            return error(401, "unauthenticated")
        if self.expire_access_once:
            self.expire_access_once = False
            return error(401, "unauthenticated")
        if request.method != "GET":
            self.check_csrf(request)
        if path.startswith("/admin/"):
            assert REFRESH_COOKIE not in request.headers["Cookie"]
        return self.admin(request, path)

    def login(self, request: httpx.Request) -> httpx.Response:
        body = request.read()
        if body != f'{{"email":"{EMAIL}","password":"{PASSWORD}"}}'.encode():
            return error(401, "invalid_credentials")
        return httpx.Response(200, json={"user_id": "u1"}, headers=self.session_cookies())

    def session_cookies(self) -> list[tuple[str, str]]:
        flags = "Secure; HttpOnly; SameSite=strict"
        return [
            ("Set-Cookie", f"{ACCESS_COOKIE}={self.access}; Path=/; {flags}"),
            ("Set-Cookie", f"{REFRESH_COOKIE}=refresh; Path=/api/v1/auth; {flags}"),
            ("Set-Cookie", f"{CSRF_COOKIE}={self.csrf}; Path=/; Secure; SameSite=strict"),
        ]

    def check_csrf(self, request: httpx.Request) -> None:
        assert request.headers[CSRF_HEADER] == self.csrf

    def admin(self, request: httpx.Request, path: str) -> httpx.Response:
        if path == "/auth/logout":
            self.signed_out = True
            return httpx.Response(204)
        if path == "/admin/media" and self.media_forbidden:
            return error(403, "forbidden")
        if path == "/admin/media":
            return self.media_page(request)
        parts = path.strip("/").split("/")
        if path.endswith("/video/uploads"):
            if self.rate_limit_once:
                self.rate_limit_once = False
                return error(429, "rate_limited", {"Retry-After": "3"})
            upload_id = f"up-{len(self.uploads)}"
            self.uploads[upload_id] = parts[2]
            headers = {"Content-Type": "video/mp4"}
            return upload(201, upload_id, "awaiting_upload", upload_url=STORAGE_URL, upload_headers=headers)
        if path.endswith("/complete"):
            return upload(202, parts[3], "pending")
        return self.finished(parts[3])

    def media_page(self, request: httpx.Request) -> httpx.Response:
        ids = sorted(self.video_status)
        first_page = "cursor" not in request.url.params
        page = ids[:2] if first_page else ids[2:]
        items = [{"exercise_id": key, "media": {"video": {"status": self.video_status[key]}}} for key in page]
        return httpx.Response(
            200, json={"items": items, "next_cursor": "next/page+1" if first_page else None}
        )

    def finished(self, upload_id: str) -> httpx.Response:
        exercise_id = self.uploads[upload_id]
        if exercise_id in self.rejects:
            return upload(200, upload_id, "rejected", reason=self.rejects[exercise_id])
        return upload(
            200, upload_id, "ready", result={"exercise_id": exercise_id, "kind": "video", "version": 1}
        )


def error(status: int, code: str, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": code}}, headers=headers)


def upload(status: int, upload_id: str, state: str, **fields: Any) -> httpx.Response:
    body = {"id": upload_id, "status": state, "reason": None, "result": None, **fields}
    return httpx.Response(status, json=body)


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waited: list[float] = []
    monkeypatch.setattr(time, "sleep", waited.append)
    return waited


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    for name in ("bench.mp4", "curl.mp4", "squat.mp4", "unknown_move.mp4"):
        (tmp_path / name).write_bytes(b"fake video " + name.encode())
    (tmp_path / "notes.txt").write_text("not a video")
    return tmp_path


def test_uploads_new_videos_and_skips_ready_and_unknown(
    folder: Path, sleeps: list[float], capsys: pytest.CaptureFixture[str]
) -> None:
    server = FakeServer(
        {"bench": "pending", "curl": "ready", "squat": "failed", "row": "pending"},
        rejects={"squat": "file_unreadable"},
    )

    summary = run("https://api.example.test", folder, EMAIL, PASSWORD, httpx.MockTransport(server))

    assert summary.ok == {"bench.mp4": "version 1"}
    assert summary.skipped == {
        "curl.mp4": "already has a video",
        "unknown_move.mp4": "not a known exercise id",
    }
    assert summary.failed == {"squat.mp4": "file_unreadable"}
    assert summary.stopped is None
    assert server.signed_out
    # Both pages of the media list were read.
    assert server.calls.count("GET /admin/media") == 2
    # The file went to storage with the signed headers only: no session cookies.
    sent = [request.content for request in server.storage_requests]
    assert sent == [b"fake video bench.mp4", b"fake video squat.mp4"]
    assert all("Cookie" not in request.headers for request in server.storage_requests)
    out = capsys.readouterr().out
    for detail in (
        "skipped  unknown_move.mp4  not a known exercise id",
        "1 ok, 2 skipped, 1 failed",
        "failed squat.mp4: file_unreadable",
    ):
        assert detail in out
    for secret in (PASSWORD, "access-", "csrf-", "refresh"):
        assert secret not in out


def test_waits_out_a_rate_limit(folder: Path, sleeps: list[float]) -> None:
    server = FakeServer({"bench": "pending"})
    server.rate_limit_once = True

    summary = run("https://api.example.test", folder, EMAIL, PASSWORD, httpx.MockTransport(server))

    assert list(summary.ok) == ["bench.mp4"]
    assert sleeps == [3]


def test_renews_the_sign_in_when_the_access_cookie_runs_out(folder: Path, sleeps: list[float]) -> None:
    server = FakeServer({"bench": "pending"})
    server.expire_access_once = True

    summary = run("https://api.example.test", folder, EMAIL, PASSWORD, httpx.MockTransport(server))

    assert list(summary.ok) == ["bench.mp4"]
    assert "POST /auth/refresh" in server.calls
    assert server.access == "access-2"


def test_a_refused_sign_in_stops_the_run(folder: Path, capsys: pytest.CaptureFixture[str]) -> None:
    server = FakeServer({"bench": "pending"})

    summary = run("https://api.example.test", folder, EMAIL, "wrong", httpx.MockTransport(server))

    assert summary.stopped == "Sign-in refused: invalid_credentials"
    assert summary.ok == summary.failed == {}
    assert server.calls == ["POST /auth/admin/login"]


def test_plain_http_works_on_localhost_only(folder: Path, sleeps: list[float]) -> None:
    server = FakeServer({"bench": "pending"})

    summary = run("http://localhost:8010", folder, EMAIL, PASSWORD, httpx.MockTransport(server))

    assert list(summary.ok) == ["bench.mp4"]
    with pytest.raises(SystemExit):
        run("http://api.example.test", folder, EMAIL, PASSWORD, httpx.MockTransport(server))


def test_a_role_without_media_access_stops_the_run_and_signs_out(folder: Path) -> None:
    server = FakeServer({"bench": "pending"})
    server.media_forbidden = True

    summary = run("https://api.example.test", folder, EMAIL, PASSWORD, httpx.MockTransport(server))

    assert summary.stopped == "403 forbidden"
    assert server.signed_out
