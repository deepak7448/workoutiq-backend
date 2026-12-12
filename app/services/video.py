"""Admin exercise videos (DECISIONS D-14, 2026-12-11; ARCHITECTURE §11a). Like images, only a clean copy is
kept: ffmpeg re-encodes every video to MP4 (H.264, AAC or no audio) with no metadata or encoder strings.
Before that:

1. the size, then the real type sniffed from the bytes (libmagic): MP4 or WebM only;
2. no hidden content: the container's top-level structure must be an allowed one and end exactly at the end
   of the file (an appended file is refused), no script or executable markers in its padding boxes (its
   metadata tags are never read: the re-encode drops them);
3. ffprobe: only the listed codecs, a video stream, a duration, at most `max_seconds` long, at most 4K.
   ffprobe fails on a stream whose decoder isn't listed (a subtitle track or cover art too), so such a file
   comes back `file_unreadable`, not `file_type_not_allowed` (API.md §19).

ffmpeg and ffprobe run as argument lists (never a shell), on a local temp file only, with the sniffed
demuxer forced (so a playlist or concat file is never read as one), `-protocol_whitelist file`, a decoder
allow-list, a pixel cap on every decoded frame, a time limit, `prlimit` caps on memory, CPU time and output
size set before they start, a cap on what they print, no environment but PATH, and in their own process
group, killed with the job.
"""

import asyncio
import contextlib
import json
import os
import signal
import tempfile
from pathlib import Path
from typing import Any, cast

import httpx
import magic

from app.clients.storage import Storage
from app.clients.video_encoder import CleanVideo, EncoderRefused, clean_remotely
from app.core.messages import ErrorCode
from app.services.file_checks import (
    SNIFF_BYTES,
    FileRefused,
    has_marker,
    log_refusal,
    read_upload,
    unreadable,
)

# The sniffed type → the only demuxer ffmpeg may use for it (its options: mov never follows the file's
# external references).
DEMUXERS = {"video/mp4": ["-f", "mov", "-enable_drefs", "0"], "video/webm": ["-f", "matroska"]}
STORED_TYPE = "video/mp4"
# Resource bounds (code, not settings): 4K in at most (every decoded frame, not only the first), stored at
# most 1920 px on the longer side.
MAX_PIXELS = 3840 * 2160
MAX_SIDE = 1920
PROBE_TIMEOUT_S = 30
# ffprobe prints a few hundred bytes for the fields read; more means something odd (and a huge print would
# all sit in the worker's memory).
MAX_STDOUT_BYTES = 1024 * 1024
READ_BYTES = 64 * 1024
ENCODE_TIMEOUT_S = 300
THREADS = 2
# Measured: a 4K clip re-encodes in 580 MB RSS with 2 threads; 1 GiB of address space is too little.
ADDRESS_SPACE_BYTES = 1536 * 1024 * 1024
# The codecs a phone or camera clip uses (user decision 2026-12-11): any other is refused, so ffmpeg never
# opens a rarely used decoder. ffmpeg's allow-list names decoders, not codecs: this build decodes AV1 with
# libdav1d and MP3 with mp3float.
ALLOWED_CODECS = frozenset({"h264", "hevc", "vp8", "vp9", "av1", "aac", "opus", "vorbis", "mp3"})
DECODERS = "h264,hevc,vp8,vp9,libdav1d,aac,opus,vorbis,mp3float,mp3"
# Nothing of the worker's environment (database, storage or store keys) reaches ffmpeg.
FFMPEG_ENV = {"PATH": "/usr/bin"}
# The MP4 top-level boxes a camera, phone or editor writes (plain and fragmented MP4); the padding ones are
# searched for markers.
MP4_TOP_LEVEL = frozenset(
    {b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"uuid", b"pdin"}
    | {b"moof", b"mfra", b"sidx", b"styp"}  # fragmented MP4
)
MP4_PADDING = frozenset({b"free", b"skip", b"wide", b"uuid"})
# WebM's top level: the EBML header, then the Segment (no Void padding, where a file could hide).
EBML_TOP_LEVEL = frozenset({0x1A45DFA3, 0x18538067})


def hidden() -> FileRefused:
    return FileRefused(ErrorCode.FILE_HAS_HIDDEN_CONTENT)


def check_mp4_end(data: bytes) -> None:
    """Walks the top-level boxes: only listed types, covering the file exactly, padding without markers."""
    at = 0
    while at < len(data):
        if len(data) - at < 8 or data[at + 4 : at + 8] not in MP4_TOP_LEVEL:
            raise hidden()  # not a box we know: something appended or slipped in
        size, header = int.from_bytes(data[at : at + 4], "big"), 8
        if size == 1:  # a 64-bit size follows the type
            size, header = int.from_bytes(data[at + 8 : at + 16], "big"), 16
        if size == 0:  # "runs to the end of the file": whatever follows would never be walked
            raise hidden()
        if size < header or at + size > len(data):
            raise unreadable()  # truncated or corrupt
        if data[at + 4 : at + 8] in MP4_PADDING and has_marker(data[at + header : at + size]):
            raise hidden()
        at += size


def ebml_number(data: bytes, at: int) -> tuple[int, int]:
    """An EBML variable-length number at `at`: (its length in bytes, its raw value with the length marker)."""
    if at >= len(data) or data[at] == 0:
        raise unreadable()
    length = 9 - data[at].bit_length()
    if at + length > len(data):
        raise unreadable()
    return length, int.from_bytes(data[at : at + length], "big")


def check_webm_end(data: bytes) -> None:
    """Walks the top-level elements: the EBML header, then the Segment, which must end the file (a Segment
    of unknown size runs to the end by definition)."""
    at = 0
    while at < len(data):
        id_length, element_id = ebml_number(data, at)
        if element_id not in EBML_TOP_LEVEL:
            raise hidden()
        size_length, raw_size = ebml_number(data, at + id_length)
        value_bits = 7 * size_length
        size = raw_size & ((1 << value_bits) - 1)
        if size == (1 << value_bits) - 1:  # all ones: unknown size
            return
        at += id_length + size_length + size
    if at != len(data):
        raise unreadable()  # the last element is cut short


CONTAINER_ENDS = {"video/mp4": check_mp4_end, "video/webm": check_webm_end}


async def output_of(process: asyncio.subprocess.Process) -> bytes:
    """Its stdout once it has exited; more than MAX_STDOUT_BYTES is unreadable (the caller kills it)."""
    stream = cast(asyncio.StreamReader, process.stdout)
    output = bytearray()
    while chunk := await stream.read(READ_BYTES):
        output += chunk
        if len(output) > MAX_STDOUT_BYTES:
            raise unreadable()
    await process.wait()
    return bytes(output)


async def run(args: list[str], timeout_s: int, max_output_bytes: int, cwd: Path) -> bytes:
    """Runs ffmpeg or ffprobe under prlimit; returns its stdout. Fails as `file_unreadable`, or
    `file_too_large` when the output passes `max_output_bytes`. However the call ends (a time-out, the job
    cancelled), the process group is gone afterwards."""
    limits = [
        "prlimit",
        f"--as={ADDRESS_SPACE_BYTES}",
        f"--cpu={timeout_s * THREADS}",
        f"--fsize={max_output_bytes}",
        "--",
    ]
    process = await asyncio.create_subprocess_exec(
        *limits,
        *args,
        cwd=cwd,
        env=FFMPEG_ENV,
        start_new_session=True,  # its own process group, so a kill reaches any child too
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        stdout = await asyncio.wait_for(output_of(process), timeout_s)
    except TimeoutError:
        raise unreadable() from None
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):  # it may have ended just now
                os.killpg(process.pid, signal.SIGKILL)
            # communicate, not wait: asyncio's wait also waits for stdout to close, which a stopped read
            # leaves open (what's left is at most a pipe's buffer).
            await process.communicate()
    if process.returncode == -signal.SIGXFSZ:
        raise FileRefused(ErrorCode.FILE_TOO_LARGE)
    if process.returncode != 0:
        raise unreadable()
    return stdout


async def probe(source: Path, demuxer: list[str]) -> dict[str, Any]:
    args = ["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-codec_whitelist", DECODERS, *demuxer]
    # Only the fields the checks read (no tags: one can be any size).
    entries = "format=duration:stream=codec_type,codec_name,width,height:stream_disposition=attached_pic"
    args += ["-print_format", "json", "-show_entries", entries, source.name]
    out = await run(args, PROBE_TIMEOUT_S, ADDRESS_SPACE_BYTES, source.parent)
    try:
        found: dict[str, Any] = json.loads(out)
    except ValueError:
        raise unreadable() from None
    return found


def checked_stream(found: dict[str, Any], max_seconds: int) -> dict[str, Any]:
    """The video stream to keep, after the codec, length and size checks. A file without a
    duration (a WebM recorded live) is unreadable: the length limit needs one."""
    streams = found.get("streams") or []
    media = [stream for stream in streams if stream.get("codec_type") in ("video", "audio")]
    if any(stream.get("codec_name") not in ALLOWED_CODECS for stream in media):
        raise FileRefused(ErrorCode.FILE_TYPE_NOT_ALLOWED)
    videos = [
        stream
        for stream in media
        if stream["codec_type"] == "video" and not stream.get("disposition", {}).get("attached_pic")
    ]
    if not videos:
        raise unreadable()
    try:
        duration = float(found["format"]["duration"])
        width, height = int(videos[0]["width"]), int(videos[0]["height"])
    except (KeyError, TypeError, ValueError):
        raise unreadable() from None
    if duration > max_seconds:
        raise FileRefused(ErrorCode.VIDEO_TOO_LONG)
    if width * height > MAX_PIXELS:
        raise FileRefused(ErrorCode.FILE_TOO_LARGE)
    return {"duration": duration, "width": width, "height": height}


def encode_args(source: Path, demuxer: list[str], max_seconds: int) -> list[str]:
    fit = f"scale='min(iw,{MAX_SIDE})':'min(ih,{MAX_SIDE})'"
    return [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
        "-protocol_whitelist", "file", "-codec_whitelist", DECODERS, "-max_pixels", str(MAX_PIXELS),
        "-threads", str(THREADS), *demuxer, "-i", source.name,
        # The first real video stream and the first audio stream, if any; no subtitles, data, chapters,
        # attachments or metadata.
        "-map", "0:V:0", "-map", "0:a:0?", "-map_metadata", "-1", "-map_chapters", "-1", "-sn", "-dn",
        "-t", str(max_seconds), "-filter_threads", "1",
        "-vf", f"{fit}:force_original_aspect_ratio=decrease:force_divisible_by=2",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-ac", "2", "-threads", str(THREADS),
        # No encoder strings in the file: x264's settings SEI (NAL type 6), the sample entry's compressor
        # name (from the `encoder` tag) and the muxer's version.
        "-bsf:v", "filter_units=remove_types=6", "-metadata:s:v", "encoder=",
        "-fflags", "+bitexact", "-flags:v", "+bitexact", "-flags:a", "+bitexact",
        "-movflags", "+faststart", "-f", "mp4", "clean.mp4",
    ]  # fmt: skip


async def clean_video(data: bytes, max_bytes: int, max_seconds: int) -> CleanVideo:
    """Videos have a worker of their own that runs one job at a time (ARCHITECTURE §10), so one encode at a
    time per worker process holds the CPU and memory above."""
    sniffed = magic.from_buffer(data[:SNIFF_BYTES], mime=True)
    if sniffed not in DEMUXERS:
        raise FileRefused(ErrorCode.FILE_TYPE_NOT_ALLOWED)
    CONTAINER_ENDS[sniffed](data)
    demuxer = DEMUXERS[sniffed]
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "source"  # a fixed name: nothing of the upload's is passed to ffmpeg
        await asyncio.to_thread(source.write_bytes, data)
        stream = checked_stream(await probe(source, demuxer), max_seconds)
        await run(encode_args(source, demuxer, max_seconds), ENCODE_TIMEOUT_S, max_bytes, source.parent)
        clean = await asyncio.to_thread((source.parent / "clean.mp4").read_bytes)
    return CleanVideo(clean, stream["width"], stream["height"], stream["duration"])


def checked_answer(video: CleanVideo, max_seconds: int) -> CleanVideo:
    """The encoder's answer, trusted no more than an upload (it decodes hostile files): an MP4 by its bytes,
    with nothing after its last box, and sizes and a length within the ceilings the encoder enforces."""
    sniffed = magic.from_buffer(video.data[:SNIFF_BYTES], mime=True)
    sizes_ok = video.width > 0 and video.height > 0 and video.width * video.height <= MAX_PIXELS
    if sniffed != STORED_TYPE or not sizes_ok or not 0 < video.duration_s <= max_seconds:
        raise FileRefused(ErrorCode.FILE_UNREADABLE)
    CONTAINER_ENDS[STORED_TYPE](video.data)
    return video


async def checked_video(
    storage: Storage, key: str, max_bytes: int, max_seconds: int, encoder: httpx.AsyncClient | None
) -> CleanVideo:
    """The whole pipeline for an uploaded video at `key`: in the encoder's own container when there is one
    (staging, prod), else in this process (dev, test). Raises FileRefused."""
    original = await read_upload(storage, key, max_bytes)
    try:
        if encoder is None:
            return await clean_video(original, max_bytes, max_seconds)
        try:
            return checked_answer(
                await clean_remotely(encoder, original, max_bytes, max_seconds), max_seconds
            )
        except EncoderRefused as refused:
            raise FileRefused(ErrorCode(refused.reason)) from None
    except FileRefused as refused:
        log_refusal(refused, original)
        raise
