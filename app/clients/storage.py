"""Private object storage over the S3 API only (ARCHITECTURE §11): presigned links for the phone, bytes for
the upload worker. Production: AWS S3 in Mumbai (D-1); dev and tests: a local MinIO (D-12). Tests use a fake.

Images reach it checked and clean, written by the API; admin videos and photos of older apps are staged
through a presigned link first. Phones read through presigned links.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from itertools import batched
from pathlib import Path
from typing import Any, Protocol

import aioboto3
from botocore.config import Config
from botocore.exceptions import ClientError

from app.core.config import Settings

# S3's limit on keys per DeleteObjects call.
DELETE_BATCH = 1000
SINGLE_DELETE_BATCH = 20  # parallel single deletes off AWS (see S3Storage.bulk_delete)
# The error codes of an object that isn't there.
MISSING = frozenset({"404", "NoSuchKey", "NotFound"})


class DeleteFailed(Exception):
    """Some objects of a delete were refused (S3 answers 200 and lists them under `Errors`). Carries the
    count only: a key names a person's folder."""


class Storage(Protocol):
    async def presign_put(self, key: str, content_type: str, size: int, expires_s: int) -> str: ...
    async def presign_get(self, key: str, content_type: str, expires_s: int) -> str: ...
    async def size_of(self, key: str) -> int | None: ...
    async def read(self, key: str) -> bytes: ...
    async def write(self, key: str, data: bytes, content_type: str) -> None: ...
    async def write_file(self, key: str, path: Path, content_type: str) -> None: ...
    async def delete(self, *keys: str) -> None: ...
    async def delete_prefix(self, prefix: str) -> None: ...


def error_code(exc: Exception) -> str | None:
    """The storage's own error code (e.g. AccessDenied, NoSuchBucket): safe to log, says what to fix."""
    return exc.response.get("Error", {}).get("Code") if isinstance(exc, ClientError) else None


def safe_disposition(content_type: str) -> str:
    """A generic file name; never one the person sent (`image/webp` → `inline; filename="file.webp"`)."""
    return f'inline; filename="file.{content_type.rsplit("/", 1)[-1]}"'


class S3Storage:
    def __init__(self, client: Any, bucket: str, bulk_delete: bool = True) -> None:
        self.client = client  # aioboto3 has no type hints
        self.bucket = bucket
        # Off AWS, DeleteObjects is refused (InvalidRequest: botocore now signs it with a CRC32 checksum where
        # Supabase Storage wants Content-MD5), so each object is deleted on its own there.
        self.bulk_delete = bulk_delete

    async def presign_put(self, key: str, content_type: str, size: int, expires_s: int) -> str:
        # Content-Type and Content-Length are signed, so the PUT must send exactly the declared type and size.
        params = {"Bucket": self.bucket, "Key": key, "ContentType": content_type, "ContentLength": size}
        url: str = await self.client.generate_presigned_url("put_object", Params=params, ExpiresIn=expires_s)
        return url

    async def presign_get(self, key: str, content_type: str, expires_s: int) -> str:
        # The response headers are fixed by the link, whatever the object says.
        params = {
            "Bucket": self.bucket,
            "Key": key,
            "ResponseContentType": content_type,
            "ResponseContentDisposition": safe_disposition(content_type),
        }
        url: str = await self.client.generate_presigned_url("get_object", Params=params, ExpiresIn=expires_s)
        return url

    async def size_of(self, key: str) -> int | None:
        """None when there is no such object."""
        try:
            head = await self.client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if error_code(exc) in MISSING:
                return None
            raise
        return int(head["ContentLength"])

    async def read(self, key: str) -> bytes:
        response = await self.client.get_object(Bucket=self.bucket, Key=key)
        async with response["Body"] as body:
            data: bytes = await body.read()
        return data

    async def write(self, key: str, data: bytes, content_type: str) -> None:
        await self.client.put_object(
            Bucket=self.bucket,
            Key=key,
            Body=data,
            ContentType=content_type,
            ContentDisposition=safe_disposition(content_type),
        )

    async def write_file(self, key: str, path: Path, content_type: str) -> None:
        """A large file (a data export) from disk, in parts, so it is never all in memory."""
        extra = {"ContentType": content_type, "ContentDisposition": safe_disposition(content_type)}
        await self.client.upload_file(str(path), self.bucket, key, ExtraArgs=extra)

    async def delete(self, *keys: str) -> None:
        """Missing objects are fine: deleting twice is the same as once. Raises DeleteFailed when S3 refused
        any of them."""
        if not self.bulk_delete:
            await self.delete_each(keys)
            return
        for batch in batched(keys, DELETE_BATCH):
            objects = [{"Key": key} for key in batch]
            response = await self.client.delete_objects(
                Bucket=self.bucket, Delete={"Objects": objects, "Quiet": True}
            )
            if response.get("Errors"):
                raise DeleteFailed(len(response["Errors"]))

    async def delete_each(self, keys: tuple[str, ...]) -> None:
        """One request per key, all tried even when some are refused (so the rest still go), then
        DeleteFailed with the count of refused ones, like DeleteObjects' `Errors`."""
        refused = 0
        for batch in batched(keys, SINGLE_DELETE_BATCH):
            results = await asyncio.gather(*(self.delete_one(key) for key in batch), return_exceptions=True)
            refused += sum(isinstance(result, BaseException) for result in results)
        if refused:
            raise DeleteFailed(refused)

    async def delete_one(self, key: str) -> None:
        try:
            await self.client.delete_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if error_code(exc) not in MISSING:  # already gone is deleted
                raise

    async def delete_prefix(self, prefix: str) -> None:
        """Every object under `prefix` (a person's folder), a page (up to 1000, S3's limit) at a time."""
        pages = self.client.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix)
        async for page in pages:
            await self.delete(*(item["Key"] for item in page.get("Contents", [])))


# One per process: a session caches botocore's service models, so building a client again (each app start,
# each test) takes a few ms instead of about 50.
SESSION = aioboto3.Session()


@asynccontextmanager
async def s3_storage(settings: Settings, endpoint_url: str | None = None) -> AsyncIterator[S3Storage]:
    """One client for the process's lifetime (its connection pool is reused)."""
    endpoint = endpoint_url or settings.s3_endpoint_url
    secret = settings.s3_secret_access_key
    # MinIO and Supabase Storage serve buckets by path; AWS by host name. botocore's default checksums (since
    # 1.36) are refused by some S3-compatible stores, so off AWS they are sent only where S3 requires them.
    checksums = "when_required" if endpoint else "when_supported"
    config = Config(
        signature_version="s3v4",
        s3={"addressing_style": "path" if endpoint else "virtual"},
        request_checksum_calculation=checksums,
        response_checksum_validation=checksums,
    )
    async with SESSION.client(
        "s3",
        endpoint_url=endpoint,
        region_name=settings.s3_region,
        aws_access_key_id=settings.s3_access_key_id,
        aws_secret_access_key=secret.get_secret_value() if secret else None,
        config=config,
    ) as client:
        yield S3Storage(client, settings.s3_private_bucket, bulk_delete=not endpoint)
