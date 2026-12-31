"""scripts/store_exercise_videos.py: our own videos are checked here and kept like an admin upload."""

from pathlib import Path

import pytest
from sqlalchemy import select

from app.models.auth import User
from app.models.catalogue import MediaFile
from scripts.store_exercise_videos import store_videos
from tests.admin.helpers import audit_actions, staff
from tests.admin.test_media import EXERCISE, FFMPEG, catalog_version, mp4, slot
from tests.conftest import Api

pytestmark = [pytest.mark.integration, pytest.mark.skipif(FFMPEG is None, reason="needs ffmpeg")]


async def run(api: Api, email: str, videos: list[Path]) -> tuple[list[str], list[str], list[str]]:
    async with api.db() as db:
        user = await db.scalar(select(User).where(User.email == email))
        assert user is not None
        summary = await store_videos(db, api.storage, api.app.state.rbac, user.id, videos)
    return summary.ok, summary.skipped, summary.failed


async def test_a_video_is_kept_once_and_bad_or_unknown_files_not(edited_catalog: Api, tmp_path: Path) -> None:
    api = edited_catalog
    admin = await staff(api, "content_editor", "editor@example.com")
    folder = tmp_path / "videos"
    folder.mkdir()
    (folder / f"{EXERCISE}.mp4").write_bytes(mp4(tmp_path))
    (folder / "not_an_exercise.mp4").write_bytes(mp4(tmp_path))
    (folder / "deadlift.mp4").write_bytes(b"<html>not a video</html>")
    before = await catalog_version(api)

    ok, skipped, failed = await run(api, "editor@example.com", sorted(folder.glob("*.mp4")))

    assert (ok, skipped, failed) == ([EXERCISE], ["not_an_exercise"], ["deadlift"])
    video = await slot(api, admin, "video")
    assert video["status"] == "ready"
    assert video["current"]["file_name"] == f"{EXERCISE}_video_v1.mp4"
    assert ("media.upload", "media", EXERCISE) in await audit_actions(api)
    assert await catalog_version(api) > before
    async with api.db() as db:
        assert (await db.scalar(select(MediaFile.content_type))) == "video/mp4"

    again = await run(api, "editor@example.com", [folder / f"{EXERCISE}.mp4"])
    assert again == ([], [EXERCISE], [])


async def test_an_account_without_media_rights_stores_nothing(edited_catalog: Api, tmp_path: Path) -> None:
    api = edited_catalog
    await staff(api, "support", "support@example.com")
    video = tmp_path / f"{EXERCISE}.mp4"
    video.write_bytes(mp4(tmp_path))

    assert await run(api, "support@example.com", [video]) == ([], [], [EXERCISE])
    assert not [key for key in api.storage.objects if key.startswith("exercises/")]
