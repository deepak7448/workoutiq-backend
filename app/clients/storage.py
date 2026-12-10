"""Private object storage over the S3 API only (ARCHITECTURE §11): presigned links for the phone, bytes for
the upload worker. Production: AWS S3 in Mumbai (D-1); dev and tests: a local MinIO (D-12). Tests use a fake.

Files never pass through the API: the phone PUTs to a presigned link and later reads through another one.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Protocol

import aioboto3
from botocore.config import Config
from botocore.exceptions import ClientError

from app.core.config import Settings


class Storage(Protocol):
    async def presign_put(self, key: str, content_type: str, size: int, expires_s: int) -> str: ...
    async def presign_get(self, key: str, content_type: str, expires_s: int) -> str: ...
    async def size_of(self, key: str) -> int | None: ...
    async def read(self, key: str) -> bytes: ...
    async def write(self, key: str, data: bytes, content_type: str) -> None: ...
    async def delete(self, *keys: str) -> None: ...


def safe_disposition(content_type: str) -> str:
    """A generic file name; never one the person sent (`image/webp` → `inline; filename="file.webp"`)."""
    return f'inline; filename="file.{content_type.rsplit("/", 1)[-1]}"'


class S3Storage:
    def __init__(self, client: Any, bucket: str) -> None:
        self.client = client  # aioboto3 has no type hints
        self.bucket = bucket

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
            if exc.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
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

    async def delete(self, *keys: str) -> None:
        """Missing objects are fine: deleting twice is the same as once."""
        if keys:
            objects = [{"Key": key} for key in keys]
            await self.client.delete_objects(Bucket=self.bucket, Delete={"Objects": objects, "Quiet": True})


# One per process: a session caches botocore's service models, so building a client again (each app start,
# each test) takes a few ms instead of about 50.
SESSION = aioboto3.Session()


@asynccontextmanager
async def s3_storage(settings: Settings, endpoint_url: str | None = None) -> AsyncIterator[S3Storage]:
    """One client for the process's lifetime (its connection pool is reused)."""
    endpoint = endpoint_url or settings.s3_endpoint_url
    secret = settings.s3_secret_access_key
    # MinIO serves buckets by path; AWS by host name.
    config = Config(signature_version="s3v4", s3={"addressing_style": "path" if endpoint else "virtual"})
    async with SESSION.client(
        "s3",
        endpoint_url=endpoint,
        region_name=settings.s3_region,
        aws_access_key_id=settings.s3_access_key_id,
        aws_secret_access_key=secret.get_secret_value() if secret else None,
        config=config,
    ) as client:
        yield S3Storage(client, settings.s3_private_bucket)
