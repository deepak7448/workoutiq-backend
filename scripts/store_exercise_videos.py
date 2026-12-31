"""Store our own exercise videos (`<exercise_id>.mp4`) straight into the database and storage, for a
server with no video encoder (user decision 2026-12-31: a one-off for the videos made by
fitzone-design/tools/exercise_pictures).

    (set -a; . ./.env.prod; set +a; uv run python -m scripts.store_exercise_videos --email me@x.com dir/)

Each file goes through the same check the worker runs (services/video.py `clean_video`: real MP4, codecs,
size, length, re-encoded), here on this computer, and is kept as the slot's next version like an admin
upload (`keep_file`: the account must be active staff allowed to upload media; audit row; catalogue
version). Needs the database and storage settings, so only someone holding the live env file can run it.
Exercises whose video is already ready are skipped, so a re-run carries on where the last one stopped.
"""

import argparse
import asyncio
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.storage import Storage, s3_storage
from app.core.config import get_settings
from app.core.errors import AppError
from app.core.permissions import Matrix, parse_matrix
from app.core.seed_files import read_seed_json
from app.db.session import create_engine
from app.repositories import media, users
from app.schemas.auth import normalize_email
from app.schemas.uploads import MB
from app.services.admin.media import CleanFile, keep_file
from app.services.file_checks import FileRefused
from app.services.meta import ConfigCache, MetaService
from app.services.video import STORED_TYPE, clean_video


@dataclass
class Summary:
    ok: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


async def store_videos(
    session: AsyncSession, storage: Storage, rbac: Matrix, user_id: uuid.UUID, videos: list[Path]
) -> Summary:
    summary = Summary()
    limits = await MetaService(session, ConfigCache()).uploads()
    await session.commit()
    for path in videos:
        key = path.stem
        row = await media.media_row(session, key)
        await session.commit()
        if row is None or any(s.kind == "video" and s.status == "ready" for s in row.media):
            print(f"skipped {key}: {'not an exercise id' if row is None else 'already has a video'}")
            summary.skipped.append(key)
            continue
        try:
            data = await asyncio.to_thread(path.read_bytes)
            video = await clean_video(data, limits.video_max_mb * MB, limits.video_max_s)
            clean = CleanFile(video.data, STORED_TYPE, video.width, video.height, video.duration_s)
            version = await keep_file(session, storage, rbac, user_id, key, "video", clean)
            await session.commit()
        except (FileRefused, AppError) as refused:
            await session.rollback()
            reason = refused.reason if isinstance(refused, FileRefused) else refused.code
            print(f"failed {key}: {reason}")
            summary.failed.append(key)
            continue
        print(f"ok {key} v{version}")
        summary.ok.append(key)
    return summary


async def store(email: str, videos: list[Path]) -> int:
    settings = get_settings()
    rbac = parse_matrix(read_seed_json(settings.seed_data_dir, "admin_demo.json"))
    engine = create_engine(settings)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session, s3_storage(settings) as storage:
            user = await users.get_by_email(session, email)
            if user is None:
                print("No account with that email.", file=sys.stderr)
                return 1
            summary = await store_videos(session, storage, rbac, user.id, videos)
    finally:
        await engine.dispose()
    print(f"\n{len(summary.ok)} ok, {len(summary.skipped)} skipped, {len(summary.failed)} failed")
    return 1 if summary.failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--email", required=True, help="the staff account the videos are stored as")
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    return asyncio.run(store(normalize_email(args.email), sorted(args.folder.glob("*.mp4"))))


if __name__ == "__main__":
    sys.exit(main())
