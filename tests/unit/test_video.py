"""Admin exercise videos (services/video.py; DECISIONS D-14, 2026-12-11): only the bytes decide the type,
nothing may follow the container's end, and only an ffmpeg re-encode without metadata is kept. The clips
are made by ffmpeg here, at test time."""

import asyncio
import json
import shutil
import struct
import subprocess
import uuid
from pathlib import Path

import pytest

from app.core.messages import ErrorCode
from app.services import video
from app.services.file_checks import FileRefused
from app.services.video import checked_stream, clean_video

FFMPEG, FFPROBE = shutil.which("ffmpeg"), shutil.which("ffprobe")
pytestmark = [pytest.mark.unit, pytest.mark.skipif(FFMPEG is None, reason="ffmpeg is not installed")]

MAX_BYTES = 100 * 1024 * 1024


def clip(folder: Path, name: str, seconds: float = 1, *options: str) -> bytes:
    """A small test-pattern clip with a tone and a title tag."""
    out = folder / name
    subprocess.run(  # noqa: S603  (fixed arguments)
        [str(FFMPEG), "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10", "-f", "lavfi", "-i", "sine=frequency=440",
         "-t", str(seconds), *options,
         "-metadata", "title=Secret location 19.07N", "-metadata", "comment=PhoneCam", "-y", str(out)],
        check=True,
    )  # fmt: skip
    return out.read_bytes()


def tags_of(data: bytes, folder: Path) -> dict[str, object]:
    path = folder / "kept.mp4"
    path.write_bytes(data)
    found = subprocess.run(  # noqa: S603  (fixed arguments)
        [str(FFPROBE), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        check=True,
        capture_output=True,
    )
    result: dict[str, object] = json.loads(found.stdout)
    return result


async def refused(data: bytes, max_seconds: int = 60) -> ErrorCode:
    with pytest.raises(FileRefused) as caught:
        await clean_video(data, MAX_BYTES, max_seconds)
    return caught.value.reason


async def test_an_mp4_is_re_encoded_to_h264_without_metadata(tmp_path: Path) -> None:
    original = clip(tmp_path, "in.mp4")

    kept = await clean_video(original, MAX_BYTES, 60)

    probe = tags_of(kept.data, tmp_path)
    codecs = sorted(stream["codec_name"] for stream in probe["streams"])  # type: ignore[attr-defined]
    assert codecs == ["aac", "h264"]
    assert (kept.width, kept.height) == (160, 120)
    assert 0.9 <= kept.duration_s <= 1.1
    assert b"Secret" not in kept.data
    assert b"PhoneCam" not in kept.data
    assert "title" not in probe["format"].get("tags", {})  # type: ignore[attr-defined]
    for encoder_string in (b"Lavf", b"Lavc", b"x264", b"libx264"):  # no muxer or encoder strings either
        assert encoder_string not in kept.data


async def test_a_webm_is_kept_as_mp4(tmp_path: Path) -> None:
    original = clip(tmp_path, "in.webm", 1, "-c:v", "libvpx-vp9", "-c:a", "libopus")

    kept = await clean_video(original, MAX_BYTES, 60)

    assert kept.data[4:8] == b"ftyp"
    assert b"Secret" not in kept.data


async def test_a_video_without_sound_stays_silent(tmp_path: Path) -> None:
    original = clip(tmp_path, "in.mp4", 1, "-an")

    kept = await clean_video(original, MAX_BYTES, 60)

    streams = tags_of(kept.data, tmp_path)["streams"]
    assert [stream["codec_type"] for stream in streams] == ["video"]  # type: ignore[attr-defined]


async def test_too_long_is_refused(tmp_path: Path) -> None:
    assert await refused(clip(tmp_path, "in.mp4", 3), max_seconds=2) == ErrorCode.VIDEO_TOO_LONG


async def test_only_the_bytes_decide_the_type(tmp_path: Path) -> None:
    text = b"<html><script>alert(1)</script></html>" * 50
    png = clip(tmp_path, "frame.png", 0.1, "-frames:v", "1")

    assert await refused(text) == ErrorCode.FILE_TYPE_NOT_ALLOWED
    assert await refused(png) == ErrorCode.FILE_TYPE_NOT_ALLOWED


async def test_data_after_the_container_is_refused(tmp_path: Path) -> None:
    mp4 = clip(tmp_path, "in.mp4")
    webm = clip(tmp_path, "in.webm", 1, "-c:v", "libvpx-vp9", "-an")
    zip_tail = b"PK\x03\x04" + b"\0" * 26 + b"payload.sh#!/bin/sh"

    assert await refused(mp4 + zip_tail) == ErrorCode.FILE_HAS_HIDDEN_CONTENT
    assert await refused(mp4 + b"\0\0\0") == ErrorCode.FILE_HAS_HIDDEN_CONTENT
    assert await refused(webm + zip_tail) == ErrorCode.FILE_HAS_HIDDEN_CONTENT


async def test_a_truncated_file_is_unreadable(tmp_path: Path) -> None:
    mp4 = clip(tmp_path, "in.mp4", 1, "-movflags", "+faststart")

    assert await refused(mp4[: len(mp4) // 2]) == ErrorCode.FILE_UNREADABLE


async def test_tags_are_never_read_and_never_kept(tmp_path: Path) -> None:
    """A tag can be any size, so ffprobe isn't asked for them; the re-encode drops them."""
    tagged = clip(tmp_path, "in.mp4", 1, "-metadata", "artist=<script>alert(1)</script>")

    kept = await clean_video(tagged, MAX_BYTES, 60)

    assert b"<script>" not in kept.data
    assert "artist" not in tags_of(kept.data, tmp_path)["format"].get("tags", {})  # type: ignore[attr-defined]


async def test_a_process_printing_too_much_is_stopped(tmp_path: Path) -> None:
    async with asyncio.timeout(5):  # the call must end at once, not run until its time limit
        with pytest.raises(FileRefused) as caught:
            await video.run(["cat", "/dev/zero"], 30, 10**6, tmp_path)

    assert caught.value.reason == ErrorCode.FILE_UNREADABLE


async def test_a_concat_playlist_is_never_read_as_one(tmp_path: Path) -> None:
    """ffmpeg would follow a playlist's file and network entries; it is refused before ffmpeg sees it."""
    playlist = b"ffconcat version 1.0\nfile '/etc/passwd'\nfile 'http://example.com/a.mp4'\n"
    hls = b"#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\nhttp://example.com/a.ts\n"

    assert await refused(playlist) == ErrorCode.FILE_TYPE_NOT_ALLOWED
    assert await refused(hls) == ErrorCode.FILE_TYPE_NOT_ALLOWED


def box(kind: bytes, body: bytes, size: int | None = None) -> bytes:
    return struct.pack(">I", 8 + len(body) if size is None else size) + kind + body


async def test_only_known_top_level_boxes_and_clean_padding(tmp_path: Path) -> None:
    """Polyglots: a file hidden in a box the walk doesn't know, in padding, or after a "to the end" box."""
    mp4 = clip(tmp_path, "in.mp4")
    zip_file = b"PK\x03\x04" + b"\0" * 26 + b"payload.sh"

    assert await refused(mp4 + box(b"junk", zip_file)) == ErrorCode.FILE_HAS_HIDDEN_CONTENT
    assert await refused(mp4 + box(b"free", zip_file)) == ErrorCode.FILE_HAS_HIDDEN_CONTENT
    assert await refused(mp4 + box(b"uuid", b"\0" * 16 + b"<script>")) == ErrorCode.FILE_HAS_HIDDEN_CONTENT
    assert await refused(mp4 + box(b"free", zip_file, size=0)) == ErrorCode.FILE_HAS_HIDDEN_CONTENT
    assert (await clean_video(mp4 + box(b"free", b"\0" * 64), MAX_BYTES, 60)).width == 160


async def test_a_webm_has_only_its_header_and_segment_at_the_top(tmp_path: Path) -> None:
    webm = clip(tmp_path, "in.webm", 1, "-c:v", "libvpx-vp9", "-an")
    void = b"\xec" + bytes([0x80 | 12]) + b"<script>x</>"  # an EBML Void element, 12 bytes

    assert await refused(webm + void) == ErrorCode.FILE_HAS_HIDDEN_CONTENT


async def test_only_the_listed_codecs_are_decoded(tmp_path: Path) -> None:
    """ffprobe and ffmpeg open only the listed decoders; a file with another codec is refused."""
    mpeg4 = clip(tmp_path, "mpeg4.mp4", 1, "-c:v", "mpeg4")
    mjpeg = clip(tmp_path, "mjpeg.mp4", 1, "-c:v", "mjpeg", "-an")
    av1 = clip(tmp_path, "av1.mp4", 1, "-c:v", "libaom-av1", "-cpu-used", "8", "-c:a", "libmp3lame")
    hevc = clip(tmp_path, "hevc.mp4", 1, "-c:v", "libx265", "-x265-params", "log-level=none")
    vp8 = clip(tmp_path, "vp8.webm", 1, "-c:v", "libvpx", "-c:a", "libvorbis")

    assert await refused(mpeg4) == ErrorCode.FILE_UNREADABLE  # ffprobe won't open its decoder
    assert await refused(mjpeg) == ErrorCode.FILE_UNREADABLE
    for allowed in (av1, hevc, vp8):
        assert (await clean_video(allowed, MAX_BYTES, 60)).width == 160


def test_a_probe_with_another_codec_is_refused() -> None:
    """The second check, on what ffprobe found."""
    stream = {"codec_type": "video", "codec_name": "h264", "width": 16, "height": 16}
    found = {"format": {"duration": "1.0"}, "streams": [stream, {"codec_type": "audio", "codec_name": "pcm"}]}

    with pytest.raises(FileRefused) as caught:
        checked_stream(found, 60)

    assert caught.value.reason == ErrorCode.FILE_TYPE_NOT_ALLOWED


def test_a_file_without_a_duration_is_unreadable() -> None:
    """A WebM recorded live has none; the length limit needs one."""
    stream = {"codec_type": "video", "codec_name": "vp9", "width": 16, "height": 16}

    with pytest.raises(FileRefused) as caught:
        checked_stream({"format": {}, "streams": [stream]}, 60)

    assert caught.value.reason == ErrorCode.FILE_UNREADABLE


def size_change_clip(folder: Path) -> bytes:
    """One second at 160x128, then one at 320x256, in one H.264 stream (sizes a multiple of 16, so the
    decoder's coded size is the frame size)."""
    parts = []
    for size in ("160x128", "320x256"):
        part = folder / f"{size}.h264"
        subprocess.run(  # noqa: S603  (fixed arguments)
            [str(FFMPEG), "-hide_banner", "-loglevel", "error", "-f", "lavfi",
             "-i", f"testsrc=size={size}:rate=10", "-t", "1", "-c:v", "libx264", "-f", "h264", "-y",
             str(part)],
            check=True,
        )  # fmt: skip
        parts.append(part.read_bytes())
    joined = folder / "joined.h264"
    joined.write_bytes(b"".join(parts))
    subprocess.run(  # noqa: S603  (fixed arguments)
        [str(FFMPEG), "-hide_banner", "-loglevel", "error", "-f", "h264", "-i", str(joined), "-c", "copy",
         "-y", str(folder / "joined.mp4")],
        check=True,
    )  # fmt: skip
    return (folder / "joined.mp4").read_bytes()


async def test_larger_frames_after_a_small_first_one_are_never_decoded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The probe sees only the first frame's size; the decoder's pixel cap holds for every frame. Here the
    cap is the first frame's size, so the larger frames stop the decode (with only a few, ffmpeg drops them
    instead)."""
    data = size_change_clip(tmp_path)
    monkeypatch.setattr(video, "MAX_PIXELS", 160 * 128)

    assert await refused(data) == ErrorCode.FILE_UNREADABLE


def running(marker: str) -> list[str]:
    found = subprocess.run(["pgrep", "-f", f"^sleep {marker}$"], capture_output=True, text=True)  # noqa: S603, S607
    return found.stdout.split()


@pytest.mark.parametrize("ending", ["cancelled", "timed_out"])
async def test_no_process_outlives_its_call(tmp_path: Path, ending: str) -> None:
    """arq's job timeout and a worker shutdown cancel the job; the process group goes with it."""
    marker = f"30.{uuid.uuid4().int % 10**6}"  # a 30 s sleep, told apart by its argument
    timeout_s = 1 if ending == "timed_out" else 60
    call = asyncio.create_task(video.run(["sleep", marker], timeout_s, 10**6, tmp_path))
    await asyncio.sleep(0.3)
    assert running(marker)

    if ending == "cancelled":
        call.cancel()
    async with asyncio.timeout(5):  # not the sleep's 30 s: the call must end at once
        with pytest.raises((asyncio.CancelledError, FileRefused)):
            await call

    assert running(marker) == []


async def test_ffmpeg_gets_no_environment_but_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://not-for-ffmpeg")

    out = await video.run(["env"], 5, 10**6, tmp_path)

    assert out.decode().split() == ["PATH=/usr/bin"]
