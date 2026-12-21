"""The shared upload pipeline (ARCHITECTURE §11a; user rules 2026-12-10). Every uploaded file goes through it
before anything of it is stored (an image sent to the API) or visible (a staged file, in the worker):

1. size: while the image is received, or from a HEAD request before a staged file is downloaded;
2. the real MIME type sniffed from the bytes (puremagic), on an allow-list. Only the bytes decide: there is
   no file name anywhere, and the declared Content-Type only signs the presigned PUT;
3. no hidden content: nothing after the image's real end (an appended zip, script or executable), and no
   script, executable or test-virus marker in the places text can hide (metadata and text chunks);
4. a safe decode: a pixel limit against decompression bombs, one frame only, `verify()`, then a fresh open
   and `load()`;
5. a re-encode from pixels only (no EXIF, GPS, XMP, ICC or comments): the main protection, since only
   pixels survive it.

No antivirus engine (user decision 2026-12-10). Videos (services/video.py: re-encoded by ffmpeg) reuse steps 1
and 3 (DECISIONS D-14, 2026-12-11).
"""

import asyncio
import hashlib
import io
import math
import re
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from typing import Any

import puremagic
import structlog
from PIL import Image, ImageOps

from app.clients.storage import Storage
from app.core.messages import ErrorCode

log = structlog.get_logger()

# Allowed sniffed MIME types, and the one Pillow decoder each may use. HEIC/HEIF isn't here: Pillow needs
# the pillow-heif plugin for it, and the phone converts iPhone photos to JPEG before uploading.
IMAGE_FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}
# The type is decided from the start of a file.
SNIFF_BYTES = 64 * 1024


def sniff_type(data: bytes) -> str | None:
    """The MIME type the bytes look like, or None when unknown or empty (then refused). Pure Python, so it
    runs where system libraries such as libmagic can't be installed (FastAPI Cloud)."""
    try:
        return puremagic.from_string(data[:SNIFF_BYTES], mime=True) or None
    except (puremagic.PureError, ValueError):
        return None


# A decompression-bomb limit: 40 MP covers phone cameras. Checked before any pixel is decoded (Pillow itself
# only warns up to twice its limit).
MAX_PIXELS = 40_000_000
# A PNG or WebP is decoded whole, a JPEG already scaled down (measured: a 40 MP WebP takes 600 MB). The phone
# sends WebP with a shorter side of 1536 px, so only a panorama over 3.3 times as long is refused.
WHOLE_MAX_PIXELS = 12_000_000
# A progressive JPEG has about 10 scans. Each one goes over the whole image again, so thousands of tiny
# ones would keep the server busy for minutes.
MAX_JPEG_SCANS = 30
Image.MAX_IMAGE_PIXELS = MAX_PIXELS
# Some encoders pad the end of a file with a few zero or 0xFF bytes.
MAX_PADDING_BYTES = 16
PADDING = b"\x00\xff\r\n\t "
# Searched (lower-cased) only in metadata, text chunks and trailing bytes, never in compressed pixel data,
# where short byte strings turn up by chance.
TEXT_MARKERS = (
    b"<script",
    b"<?php",
    b"<?=",
    b"<html",
    b"<svg",
    b"<iframe",
    b"javascript:",
    b"#!/",
    b"<%",  # ASP / JSP
    b"eicar-standard-antivirus-test-file",
)
# Executable and archive headers (case as written).
BINARY_MARKERS = (b"\x7fELF", b"PK\x03\x04", b"%PDF-")
# EXIF IFDs with text tags besides the first: Exif, GPS, Interop.
EXIF_IFDS = (0x8769, 0x8825, 0xA005)
# EXIF text kept in bytes: Windows' XPTitle, XPComment, XPAuthor, XPKeywords, XPSubject (UTF-16LE), and
# UserComment (an 8-byte charset header, then the text). Other byte tags (MakerNote, ...) are binary and
# not searched: short markers turn up in binary data by chance.
EXIF_XP_TAGS = frozenset({0x9C9B, 0x9C9C, 0x9C9D, 0x9C9E, 0x9C9F})
EXIF_USER_COMMENT = 0x9286
# Chunks searched as they are stored: all but the image data and those read decoded instead (compressed text
# and ICC through Pillow's `info`, EXIF through its tag values; raw, they are compressed or hold a compressed
# thumbnail).
PNG_NOT_SEARCHED = frozenset({b"IHDR", b"PLTE", b"IDAT", b"IEND", b"iCCP", b"zTXt", b"iTXt", b"eXIf"})
WEBP_NOT_SEARCHED = frozenset({b"VP8 ", b"VP8L", b"VP8X", b"ALPH", b"ANIM", b"ANMF", b"EXIF"})
PARSE_ERRORS = (OSError, SyntaxError, ValueError)
# One check at a time per process: the smallest server has 500 MB. In a thread of its own, so waiting checks
# don't take the threads other requests use.
CHECK_THREAD = ThreadPoolExecutor(max_workers=1, thread_name_prefix="file-check")
WHITE = (255, 255, 255)
JPEG_SOS, JPEG_EOI = 0xDA, 0xD9  # start of a scan, end of the image
# Start-of-frame markers (C4, C8 and CC are other segments); baseline and extended sequential first.
JPEG_FRAMES = frozenset({*range(0xC0, 0xD0)} - {0xC4, 0xC8, 0xCC})
JPEG_BASELINE = frozenset({0xC0, 0xC1})


class FileRefused(Exception):
    """The upload is rejected; `reason` is shown to the person (`errors.<reason>`)."""

    def __init__(self, reason: ErrorCode) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class CleanImage:
    """WebP files made from pixels only."""

    data: bytes
    thumb: bytes | None
    width: int
    height: int


def unreadable() -> FileRefused:
    return FileRefused(ErrorCode.FILE_UNREADABLE)


def png_chunks(data: bytes) -> Iterator[tuple[bytes, bytes, int]]:
    """(type, data, offset just past the chunk) up to IEND; a file without IEND is unreadable."""
    at = 8
    while at + 12 <= len(data):
        length = int.from_bytes(data[at : at + 4], "big")
        chunk_type = data[at + 4 : at + 8]
        end = at + 12 + length  # length, type, data, CRC
        yield chunk_type, data[at + 8 : at + 8 + length], end
        if chunk_type == b"IEND":
            return
        at = end
    raise unreadable()


def png_end(data: bytes) -> int:
    for chunk_type, _, end in png_chunks(data):
        if chunk_type == b"IEND":
            return end
    raise unreadable()


def jpeg_markers(data: bytes) -> Iterator[tuple[int, int, int]]:
    """(marker, its offset, the offset just past it) of each segment up to EOI, which ends the image; a file
    without it is unreadable."""
    at = 2
    while at + 1 < len(data):
        if data[at] != 0xFF:
            raise unreadable()
        marker = data[at + 1]
        if marker == 0xFF:  # fill byte
            at += 1
            continue
        if marker == JPEG_EOI:
            yield marker, at, at + 2
            return
        if 0xD0 <= marker <= 0xD7 or marker == 0x01:  # markers without a length
            at += 2
            continue
        start, at = at, at + 2 + int.from_bytes(data[at + 2 : at + 4], "big")
        if marker == JPEG_SOS:
            at = scan_data_end(data, at)
        yield marker, start, at
    raise unreadable()  # no EOI: truncated


def jpeg_end(data: bytes) -> int:
    """Found by walking the segments: a payload appended after the image may hold FFD9 bytes too, so searching
    for the last one isn't enough."""
    return next(end for marker, _, end in jpeg_markers(data) if marker == JPEG_EOI)


def scan_data_end(data: bytes, at: int) -> int:
    """Past a scan's compressed data: the next 0xFF that isn't a stuffed 0x00 or a restart marker."""
    while (at := data.find(b"\xff", at)) != -1 and at + 1 < len(data):
        follower = data[at + 1]
        if follower != 0x00 and not 0xD0 <= follower <= 0xD7:
            return at
        at += 2
    raise unreadable()


def webp_end(data: bytes) -> int:
    """The RIFF container's own length (padded to even)."""
    if data[8:12] != b"WEBP":
        raise unreadable()
    end = 8 + int.from_bytes(data[4:8], "little")
    end += end % 2
    if end > len(data):
        raise unreadable()
    return end


def webp_chunks(data: bytes) -> Iterator[tuple[bytes, bytes]]:
    """(fourcc, data) of each chunk inside the RIFF container."""
    at, end = 12, webp_end(data)
    while at + 8 <= end:
        length = int.from_bytes(data[at + 4 : at + 8], "little")
        yield data[at : at + 4], data[at + 8 : at + 8 + length]
        at += 8 + length + length % 2


IMAGE_END = {"PNG": png_end, "JPEG": jpeg_end, "WEBP": webp_end}


def stored_chunks(data: bytes, image_format: str) -> Iterator[bytes]:
    """PNG and WebP chunks that may hold text, as stored (JPEG segments come through Pillow's `applist`)."""
    if image_format == "PNG":
        yield from (body for kind, body, _ in png_chunks(data) if kind not in PNG_NOT_SEARCHED)
    elif image_format == "WEBP":
        yield from (body for kind, body in webp_chunks(data) if kind not in WEBP_NOT_SEARCHED)


def trailing_bytes(data: bytes, image_format: str) -> bytes:
    """Refuses anything after the image's real end beyond a little padding; returns that padding."""
    trailing = data[IMAGE_END[image_format](data) :]
    if len(trailing) > MAX_PADDING_BYTES or trailing.strip(PADDING):
        raise FileRefused(ErrorCode.FILE_HAS_HIDDEN_CONTENT)
    return trailing


def as_bytes(value: object) -> bytes | None:
    if isinstance(value, str):
        return value.encode()
    return value if isinstance(value, bytes) else None


def hidden_text(image: Any) -> Iterator[bytes]:
    """Where text can hide: XMP, ICC, PNG tEXt/iTXt/zTXt (decompressed by Pillow), JPEG COM, the other JPEG
    APPn segments, and the EXIF tag values. Not the raw EXIF block: it holds a compressed thumbnail, where
    short markers turn up by chance (the re-encode drops the thumbnail anyway)."""
    for name, value in image.info.items():
        if name != "exif" and (blob := as_bytes(value)) is not None:
            yield blob
    for _, segment in getattr(image, "applist", []):
        if not segment.startswith((b"Exif\0", b"ICC_PROFILE\0")):  # read above / below
            yield segment
    exif = image.getexif()
    for tags in (exif, *(exif.get_ifd(ifd) for ifd in EXIF_IFDS)):
        for tag, value in tags.items():
            yield from exif_text(tag, value)


def exif_text(tag: int, value: object) -> Iterator[bytes]:
    """The text of an EXIF tag, decoded; nothing for numbers and binary tags."""
    if isinstance(value, str):
        yield value.encode()
    elif isinstance(value, bytes) and tag in EXIF_XP_TAGS:
        yield value.decode("utf-16-le", "replace").encode()
    elif isinstance(value, bytes) and tag == EXIF_USER_COMMENT:
        charset, text = value[:8], value[8:]
        if charset.startswith(b"UNICODE"):  # byte order follows the file's: try both
            yield text.decode("utf-16-le", "replace").encode()
            yield text.decode("utf-16-be", "replace").encode()
        else:
            yield text


def has_marker(blob: bytes) -> bool:
    lowered = blob.lower()
    if any(marker in lowered for marker in TEXT_MARKERS):
        return True
    if any(marker in blob for marker in BINARY_MARKERS):
        return True
    return has_pe_header(blob)


def has_pe_header(blob: bytes) -> bool:
    """A Windows executable: "MZ" whose header points (at 0x3C) to a "PE\\0\\0" signature."""
    for match in re.finditer(rb"MZ", blob):
        start = match.start()
        offset = int.from_bytes(blob[start + 0x3C : start + 0x40], "little")
        if blob[start + offset : start + offset + 4] == b"PE\0\0":
            return True
    return False


def open_image(data: bytes, image_format: str) -> Any:
    try:
        return Image.open(io.BytesIO(data), formats=[image_format])
    except Image.DecompressionBombError:
        raise FileRefused(ErrorCode.FILE_TOO_LARGE) from None
    except PARSE_ERRORS:
        raise unreadable() from None


def most_pixels(data: bytes, image_format: str) -> int:
    """Only a baseline JPEG with one scan of all its channels is decoded already scaled down; for any other,
    libjpeg first holds the whole image (also a progressive one with a single scan)."""
    if image_format != "JPEG":
        return WHOLE_MAX_PIXELS
    frames, scans = [], []
    for marker, at, _ in jpeg_markers(data):
        # The channel counts: SOF's after precision, height and width; SOS's first.
        if marker in JPEG_FRAMES:
            frames.append((marker, data[at + 9 : at + 10]))
        elif marker == JPEG_SOS:
            scans.append(data[at + 4 : at + 5])
    if len(scans) > MAX_JPEG_SCANS:
        raise unreadable()
    if len(frames) == len(scans) == 1 and frames[0][0] in JPEG_BASELINE and frames[0][1] == scans[0]:
        return MAX_PIXELS
    return WHOLE_MAX_PIXELS


def decode(data: bytes, max_side: int, min_side: int) -> Any:
    """Steps 2 to 4, and the shorter side at least `min_side`. Raises FileRefused. A JPEG is decoded at the
    smallest scale still at least `max_side` (libjpeg's draft mode), which saves most of the memory of a big
    photo."""
    image_format = IMAGE_FORMATS.get(sniff_type(data) or "")
    if image_format is None:
        raise FileRefused(ErrorCode.FILE_TYPE_NOT_ALLOWED)  # SVG, HTML, PDF, archives, scripts, ...
    trailing = trailing_bytes(data, image_format)
    with open_image(data, image_format) as probe:
        try:
            probe.verify()  # structure and checksums, without decoding; leaves the file unusable
        except PARSE_ERRORS:
            raise unreadable() from None
    image = open_image(data, image_format)
    if getattr(image, "n_frames", 1) > 1:
        raise FileRefused(ErrorCode.FILE_TYPE_NOT_ALLOWED)  # animated
    if image.width * image.height > most_pixels(data, image_format):
        raise FileRefused(ErrorCode.FILE_TOO_LARGE)
    if min(image.width, image.height) < min_side:
        raise FileRefused(ErrorCode.IMAGE_TOO_SMALL)
    if image_format == "JPEG":
        # The smallest scale whose longer side is still at least `max_side`.
        scale = max_side / max(image.width, image.height)
        image.draft("RGB", (math.ceil(image.width * scale), math.ceil(image.height * scale)))
        # Not scaled down enough to fit: a JPEG may be scaled by 1/8 at most.
        if image.width * image.height > WHOLE_MAX_PIXELS:
            raise FileRefused(ErrorCode.FILE_TOO_LARGE)
    try:
        image.load()  # a truncated or corrupt file fails here
        # After load(): a PNG's text chunks after the pixel data are read only then.
        texts = (trailing, *hidden_text(image), *stored_chunks(data, image_format))
        hidden = any(has_marker(blob) for blob in texts)
    except PARSE_ERRORS:
        raise unreadable() from None
    if hidden:
        raise FileRefused(ErrorCode.FILE_HAS_HIDDEN_CONTENT)
    return image


def webp(image: Image.Image, quality: int) -> bytes:
    out = io.BytesIO()
    # A new file from pixels only: no metadata of the original is passed to save().
    image.save(out, "WEBP", quality=quality)
    return out.getvalue()


def flat_rgb(image: Image.Image) -> Image.Image:
    """RGB, with any transparency laid on white (a transparent PNG avatar would turn black otherwise)."""
    if image.mode == "RGB":
        return image
    if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
        rgba = image.convert("RGBA")
        flat = Image.new("RGB", rgba.size, WHITE)
        flat.paste(rgba, mask=rgba.getchannel("A"))
        return flat
    return image.convert("RGB")


def clean_image(
    data: bytes, max_side: int, thumb_side: int | None, quality: int, min_side: int = 0
) -> CleanImage:
    """Steps 2 to 5; CPU work, so run in CHECK_THREAD. Shrunk in place before anything else, so only the small
    image is turned and converted."""
    with decode(data, max_side, min_side) as decoded:
        decoded.thumbnail((max_side, max_side))  # only ever shrinks, keeps the aspect ratio
        # Turned upright by its orientation tag before the tags are dropped.
        ImageOps.exif_transpose(decoded, in_place=True)
        image = flat_rgb(decoded)
        main, (width, height) = webp(image, quality), image.size
        thumb = None
        if thumb_side:
            image.thumbnail((thumb_side, thumb_side))
            thumb = webp(image, quality)
    return CleanImage(main, thumb, width, height)


async def read_upload(storage: Storage, key: str, max_bytes: int) -> bytes:
    """Step 1: the size from a HEAD request, then the bytes. Raises FileRefused."""
    size = await storage.size_of(key)
    if size is None:
        raise unreadable()  # never uploaded
    if size > max_bytes:
        raise FileRefused(ErrorCode.FILE_TOO_LARGE)
    return await storage.read(key)


def log_refusal(refused: FileRefused, original: bytes) -> None:
    """A security event: the reason and a hash prefix to match reports, never the content or person."""
    digest = hashlib.sha256(original).hexdigest()
    log.warning("upload_refused", reason=refused.reason, sha256_prefix=digest[:12])


async def checked_image(
    original: bytes, max_side: int, thumb_side: int | None, quality: int, min_side: int = 0
) -> CleanImage:
    """The pipeline for an image's bytes, after step 1. Raises FileRefused."""
    check = partial(clean_image, original, max_side, thumb_side, quality, min_side)
    try:
        return await asyncio.get_running_loop().run_in_executor(CHECK_THREAD, check)
    except FileRefused as refused:
        log_refusal(refused, original)
        raise
    except Exception as exc:  # a strange file the libraries stumble over, e.g. in its EXIF
        log.warning("file_check_failed", error_type=type(exc).__name__)
        raise unreadable() from None
