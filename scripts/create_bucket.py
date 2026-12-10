"""Makes the private photo bucket on the local MinIO (`make bucket`); safe to run again. Production buckets
are made with the cloud account (phase 11), never by the app, with the same lifecycle rule."""

import asyncio

from app.clients.storage import S3Storage, s3_storage
from app.core.config import get_settings

# Upload staging files are deleted by the worker; any it couldn't delete (a crash, an abandoned upload)
# expire after a day.
STAGING_LIFECYCLE = {
    "Rules": [
        {
            "ID": "expire-staging",
            "Filter": {"Prefix": "staging/"},
            "Status": "Enabled",
            "Expiration": {"Days": 1},
        }
    ]
}


async def prepare_bucket(storage: S3Storage) -> None:
    found = await storage.client.list_buckets()
    if storage.bucket not in {bucket["Name"] for bucket in found["Buckets"]}:
        await storage.client.create_bucket(Bucket=storage.bucket)
    await storage.client.put_bucket_lifecycle_configuration(
        Bucket=storage.bucket, LifecycleConfiguration=STAGING_LIFECYCLE
    )


async def main() -> None:
    async with s3_storage(get_settings()) as storage:
        await prepare_bucket(storage)
        print(f"{storage.bucket} ready (staging/ expires after 1 day)")


if __name__ == "__main__":
    asyncio.run(main())
