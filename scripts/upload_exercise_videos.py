"""Upload a folder of exercise videos (`<exercise_id>.mp4`) through the admin media API.

    uv run python -m scripts.upload_exercise_videos https://server.example folder/

Asks for a staff email and password (never taken as an argument, stored or printed). Exercises whose video is
already ready are skipped, so a re-run carries on where the last one stopped. Files go one at a time.
"""

import argparse
import contextlib
import getpass
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from app.api.deps import CSRF_COOKIE, CSRF_HEADER, REFRESH_COOKIE

API = "/api/v1"
VIDEO_TYPES = {".mp4": "video/mp4", ".webm": "video/webm"}
LOCAL_HOSTS = {"localhost", "127.0.0.1"}
POLL_EVERY_S = 2
# The server's check of one video may wait behind others in its queue.
POLL_FOR_S = 15 * 60
MAX_RATE_LIMIT_WAITS = 5
# Caps one Retry-After wait, so a bad header can't park the script for hours.
MAX_WAIT_S = 120
DONE_STATUSES = {"ready", "rejected", "expired"}


class ApiError(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(f"{status} {code}")
        self.status = status
        self.code = code


class Stop(Exception):
    """Every later file would fail the same way, so the run ends."""


@dataclass
class Summary:
    # File name → what happened to it.
    ok: dict[str, str] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)
    failed: dict[str, str] = field(default_factory=dict)
    stopped: str | None = None  # why the run ended early

    def record(self, outcome: str, name: str, detail: str) -> None:
        getattr(self, outcome)[name] = detail
        print(f"{outcome:<8} {name}  {detail}", flush=True)


def error_code(response: httpx.Response) -> str:
    try:
        return str(response.json()["error"]["code"])
    except (ValueError, KeyError, TypeError):
        return f"http_{response.status_code}"


def retry_after_s(response: httpx.Response) -> int:
    try:
        return min(max(int(response.headers.get("Retry-After", "")), 1), MAX_WAIT_S)
    except ValueError:
        return POLL_EVERY_S


class AdminApi:
    """A staff sign-in: the server's session cookies plus the CSRF header it asks for on writes."""

    def __init__(self, base_url: str, transport: httpx.BaseTransport | None = None) -> None:
        url = httpx.URL(base_url)
        if url.scheme != "https" and url.host not in LOCAL_HOSTS:
            raise SystemExit("Use an https:// server URL (plain http only for localhost).")
        self.api = httpx.Client(base_url=base_url, transport=transport, timeout=60)
        # Sent by hand: httpx's cookie jar never sends Secure cookies to a plain-http local server.
        self.cookies: dict[str, str] = {}
        # The presigned PUT goes to storage, which must never get the session cookies.
        self.storage = httpx.Client(transport=transport, timeout=300)

    def close(self) -> None:
        self.api.close()
        self.storage.close()

    def call(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """One request with the session cookies (the refresh one only to /auth) and the CSRF header."""
        sent = {
            name: value
            for name, value in self.cookies.items()
            if name != REFRESH_COOKIE or path.startswith("/auth/")
        }
        headers = {CSRF_HEADER: self.cookies.get(CSRF_COOKIE, "")}
        if sent:
            headers["Cookie"] = "; ".join(f"{name}={value}" for name, value in sent.items())
        response = self.api.request(method, API + path, headers=headers, **kwargs)
        self.cookies.update(response.cookies)
        return response

    def send(
        self, method: str, path: str, json: dict[str, Any] | None = None, params: dict[str, Any] | None = None
    ) -> httpx.Response:
        """One API call: waits out 429s, and renews the sign-in once when the access cookie has run out."""
        renewed = False
        for _ in range(MAX_RATE_LIMIT_WAITS + 1):
            response = self.call(method, path, json=json, params=params)
            if response.status_code == 429:
                time.sleep(retry_after_s(response))
                continue
            if response.status_code == 401 and not renewed and path != "/auth/admin/login":
                self.renew()
                renewed = True
                continue
            if response.is_error:
                raise ApiError(response.status_code, error_code(response))
            return response
        raise ApiError(429, "rate_limited")

    def renew(self) -> None:
        response = self.call("POST", "/auth/refresh")
        if response.status_code != 204:
            raise Stop(f"The sign-in ended ({error_code(response)}). Run the script again to carry on.")

    def sign_in(self, email: str, password: str) -> None:
        try:
            self.send("POST", "/auth/admin/login", {"email": email, "password": password})
        except ApiError as error:
            raise Stop(f"Sign-in refused: {error.code}") from None

    def sign_out(self) -> None:
        # A failed sign-out is harmless: the sign-in ends by itself.
        with contextlib.suppress(ApiError, Stop, httpx.TransportError):
            self.send("POST", "/auth/logout")

    def video_status(self) -> dict[str, str]:
        """Every listed exercise id → its video slot's status."""
        statuses: dict[str, str] = {}
        params: dict[str, Any] = {"limit": 500}
        while True:
            page = self.send("GET", "/admin/media", params=params).json()
            for row in page["items"]:
                statuses[row["exercise_id"]] = row["media"]["video"]["status"]
            if not page["next_cursor"]:
                return statuses
            params["cursor"] = page["next_cursor"]

    def upload(self, exercise_id: str, video: Path) -> dict[str, Any]:
        """Start → PUT the file → complete → wait for the server's check. Returns the finished `Upload`."""
        content = video.read_bytes()
        body = {"content_type": VIDEO_TYPES[video.suffix.lower()], "size": len(content)}
        upload = self.send("POST", f"/admin/media/{exercise_id}/video/uploads", body).json()
        put = self.storage.put(upload["upload_url"], headers=upload["upload_headers"], content=content)
        if put.is_error:
            raise ApiError(put.status_code, "storage_put_failed")
        self.send("POST", f"/admin/media/uploads/{upload['id']}/complete")
        return self.wait_for(upload["id"])

    def wait_for(self, upload_id: str) -> dict[str, Any]:
        deadline = time.monotonic() + POLL_FOR_S
        while True:
            upload: dict[str, Any] = self.send("GET", f"/admin/media/uploads/{upload_id}").json()
            if upload["status"] in DONE_STATUSES or time.monotonic() > deadline:
                return upload
            time.sleep(POLL_EVERY_S)


def upload_one(admin: AdminApi, video: Path, statuses: dict[str, str], summary: Summary) -> None:
    exercise_id = video.stem
    if exercise_id not in statuses:
        summary.record("skipped", video.name, "not a known exercise id")
        return
    if statuses[exercise_id] == "ready":
        summary.record("skipped", video.name, "already has a video")
        return
    try:
        upload = admin.upload(exercise_id, video)
    except ApiError as error:
        if error.code == "video_uploads_off":
            raise Stop("This server checks no videos (video_uploads_off).") from None
        summary.record("failed", video.name, error.code)
        return
    except httpx.TransportError as error:
        summary.record("failed", video.name, f"network: {type(error).__name__}")
        return
    if upload["status"] == "ready":
        summary.record("ok", video.name, f"version {upload['result']['version']}")
    elif upload["status"] in DONE_STATUSES:
        summary.record("failed", video.name, upload["reason"] or upload["status"])
    else:
        summary.record("failed", video.name, f"still {upload['status']} after {POLL_FOR_S // 60} min")


def run(
    base_url: str, folder: Path, email: str, password: str, transport: httpx.BaseTransport | None = None
) -> Summary:
    videos = sorted(path for path in folder.iterdir() if path.suffix.lower() in VIDEO_TYPES)
    summary = Summary()
    admin = AdminApi(base_url, transport)
    try:
        admin.sign_in(email, password)
        try:
            statuses = admin.video_status()
            for video in videos:
                upload_one(admin, video, statuses, summary)
        finally:
            admin.sign_out()
    except (Stop, ApiError, httpx.TransportError) as stop:
        summary.stopped = str(stop) or type(stop).__name__
        print(f"Stopped: {summary.stopped}", file=sys.stderr)
    finally:
        admin.close()
    print(f"\n{len(summary.ok)} ok, {len(summary.skipped)} skipped, {len(summary.failed)} failed")
    for name, reason in summary.failed.items():
        print(f"  failed {name}: {reason}")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("server", help="base URL, e.g. http://localhost:8010")
    parser.add_argument("folder", type=Path, help="folder of <exercise_id>.mp4 files")
    args = parser.parse_args()
    if not args.folder.is_dir():
        print(f"Not a folder: {args.folder}", file=sys.stderr)
        return 1
    print("Signing in here signs this staff account out of its other session (one device at a time).")
    email = input("Staff email: ").strip()
    password = getpass.getpass("Password: ")
    summary = run(args.server, args.folder, email, password)
    return 1 if summary.failed or summary.stopped else 0


if __name__ == "__main__":
    sys.exit(main())
