"""The photo flow against a real S3 API: a local MinIO (`make minio`), never a cloud account. Skipped when
TEST_S3_ENDPOINT_URL is unset."""

import asyncio
import io
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image

from app.clients.storage import S3Storage, s3_storage
from app.core.config import get_settings
from app.services.file_checks import checked_image
from scripts.create_bucket import prepare_bucket

pytestmark = pytest.mark.integration

CAMERA_MAKE = 0x010F
GPS_IFD = 0x8825


@pytest.fixture
async def minio() -> AsyncIterator[S3Storage]:
    settings = get_settings()  # the MinIO keys from the environment, not the test fixture's offline ones
    if not settings.test_s3_endpoint_url:
        pytest.skip("TEST_S3_ENDPOINT_URL is unset (run `make minio`)")
    async with s3_storage(settings, settings.test_s3_endpoint_url) as storage:
        await prepare_bucket(storage)
        yield storage


def photo_with_gps() -> bytes:
    exif = Image.Exif()
    exif[CAMERA_MAKE] = "PhoneCam"
    exif[GPS_IFD] = {1: "N", 2: (19.0, 4.0, 0.0), 3: "E", 4: (72.0, 52.0, 0.0)}
    out = io.BytesIO()
    Image.new("RGB", (3000, 2000), (90, 120, 200)).save(out, "JPEG", exif=exif.tobytes())
    return out.getvalue()


async def put(url: str, data: bytes, headers: dict[str, Any]) -> httpx.Response:
    async with httpx.AsyncClient() as client:
        return await client.put(url, content=data, headers=headers)


async def test_presigned_put_check_and_owner_link(minio: S3Storage) -> None:
    data = photo_with_gps()
    key = "staging/s3-test"
    url = await minio.presign_put(key, "image/jpeg", len(data), 300)

    wrong_type = await put(url, data, {"Content-Type": "text/html"})
    wrong_size = await put(url, data + b"more", {"Content-Type": "image/jpeg"})
    uploaded = await put(url, data, {"Content-Type": "image/jpeg"})
    clean = await checked_image(minio, key, 10 * 1024 * 1024, 2048, 400, 85)
    await minio.write("users/s3-test/photo.webp", clean.data, "image/webp")
    link = await minio.presign_get("users/s3-test/photo.webp", "image/webp", 300)
    async with httpx.AsyncClient() as client:
        served = await client.get(link)
    await minio.delete(key, "users/s3-test/photo.webp")

    assert (wrong_type.status_code, wrong_size.status_code) == (403, 403)  # both are signed
    assert uploaded.status_code == 200
    assert max(clean.width, clean.height) == 2048
    assert served.headers["content-type"] == "image/webp"
    assert served.headers["content-disposition"] == 'inline; filename="file.webp"'
    kept = Image.open(io.BytesIO(served.content))
    assert not kept.getexif()
    assert b"PhoneCam" not in served.content
    assert await minio.size_of(key) is None


async def test_staging_files_expire_after_a_day(minio: S3Storage) -> None:
    """The bucket's lifecycle rule removes staging files the worker couldn't (ARCHITECTURE §11)."""
    found = await minio.client.get_bucket_lifecycle_configuration(Bucket=minio.bucket)

    (rule,) = found["Rules"]
    assert rule["Filter"]["Prefix"] == "staging/"
    assert (rule["Status"], rule["Expiration"]["Days"]) == ("Enabled", 1)


async def test_a_large_file_goes_up_in_parts(minio: S3Storage, tmp_path: Path) -> None:
    """`write_file` (data exports): over boto's 8 MB multipart threshold, with the fixed headers."""
    export = tmp_path / "export.zip"
    export.write_bytes(b"PK" + b"0" * (9 * 1024 * 1024))

    await minio.write_file("exports/s3-test/e1.zip", export, "application/zip")
    head = await minio.client.head_object(Bucket=minio.bucket, Key="exports/s3-test/e1.zip")
    await minio.delete("exports/s3-test/e1.zip")

    assert head["ContentLength"] == export.stat().st_size
    assert (head["ContentType"], head["ContentDisposition"]) == (
        "application/zip",
        'inline; filename="file.zip"',
    )


async def test_a_prefix_is_emptied_past_one_page_and_nothing_else_goes(minio: S3Storage) -> None:
    """A person's folder with more than S3's 1000 keys a page (and a delete call), next to `u10/`, which
    shares the `u1` start but not the folder."""
    limit = asyncio.Semaphore(50)

    async def put(key: str) -> None:
        async with limit:
            await minio.write(key, b"x", "image/webp")

    await asyncio.gather(*(put(f"users/s3-u1/photos/{number}.webp") for number in range(1205)))
    await put("users/s3-u10/keep.webp")

    await minio.delete_prefix("users/s3-u1/")

    assert await minio.size_of("users/s3-u1/photos/3.webp") is None
    assert await minio.size_of("users/s3-u1/photos/1204.webp") is None
    assert await minio.size_of("users/s3-u10/keep.webp") == 1
    await minio.delete("users/s3-u10/keep.webp")


async def test_more_than_1000_keys_are_deleted_in_one_call(minio: S3Storage) -> None:
    keys = [f"staging/s3-many-{number}" for number in range(1001)]
    for key in (keys[0], keys[-1]):
        await minio.write(key, b"x", "image/jpeg")

    await minio.delete(*keys)  # S3 refuses a single request with more than 1000

    assert await minio.size_of(keys[0]) is None
    assert await minio.size_of(keys[-1]) is None
