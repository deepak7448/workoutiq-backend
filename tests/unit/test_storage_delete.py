"""S3Storage.delete against a recording client: S3 takes at most 1000 keys per call and reports refused keys
in a 200 answer, which must not pass as deleted."""

import uuid
from typing import Any

import pytest
from botocore.exceptions import ClientError

from app.clients.storage import DeleteFailed, S3Storage
from app.services.retention import FileRows, delete_files

pytestmark = pytest.mark.unit


class RecordingClient:
    def __init__(self, errors: list[dict[str, str]] | None = None) -> None:
        self.calls: list[list[str]] = []
        self.errors = errors

    async def delete_objects(self, Bucket: str, Delete: dict[str, Any]) -> dict[str, Any]:
        self.calls.append([item["Key"] for item in Delete["Objects"]])
        return {"Errors": self.errors} if self.errors else {}


async def test_keys_go_in_batches_of_1000() -> None:
    client = RecordingClient()
    keys = [f"staging/{number}" for number in range(2500)]

    await S3Storage(client, "private").delete(*keys)

    assert [len(call) for call in client.calls] == [1000, 1000, 500]
    assert [key for call in client.calls for key in call] == keys


async def test_no_keys_is_no_call() -> None:
    client = RecordingClient()

    await S3Storage(client, "private").delete()

    assert client.calls == []


async def test_a_refused_key_raises_with_the_count_only() -> None:
    client = RecordingClient(errors=[{"Key": "users/u1/a.webp", "Code": "AccessDenied", "Message": "no"}])

    with pytest.raises(DeleteFailed) as failed:
        await S3Storage(client, "private").delete("users/u1/a.webp")

    assert str(failed.value) == "1"  # never the key: it names a person's folder


class SingleDeleteClient:
    def __init__(self, refuse: dict[str, str] | None = None) -> None:
        self.deleted: list[str] = []
        self.refuse = refuse or {}  # key -> the storage's error code

    async def delete_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        if Key in self.refuse:
            raise ClientError({"Error": {"Code": self.refuse[Key], "Message": "no"}}, "DeleteObject")
        self.deleted.append(Key)
        return {}


async def test_off_aws_each_key_is_deleted_on_its_own() -> None:
    """Supabase Storage refuses DeleteObjects (it wants Content-MD5, botocore sends a CRC32 checksum)."""
    client = SingleDeleteClient()
    keys = [f"users/u/avatar/{number}" for number in range(45)]

    await S3Storage(client, "private", bulk_delete=False).delete(*keys)

    assert sorted(client.deleted) == sorted(keys)


def refusing_storage() -> tuple[SingleDeleteClient, S3Storage]:
    client = SingleDeleteClient(refuse={"users/u2/b": "AccessDenied", "users/u3/gone": "NoSuchKey"})
    return client, S3Storage(client, "private", bulk_delete=False)


KEYS = ("users/u1/a", "users/u2/b", "users/u3/gone", "users/u4/c")


async def test_off_aws_a_refused_key_raises_after_the_others_are_deleted() -> None:
    client, storage = refusing_storage()

    with pytest.raises(DeleteFailed) as failed:
        await storage.delete(*KEYS)

    assert str(failed.value) == "1"  # a missing object counts as deleted; never the key
    assert sorted(client.deleted) == ["users/u1/a", "users/u4/c"]


async def test_retention_keeps_only_the_refused_files_row() -> None:
    _, storage = refusing_storage()
    rows: FileRows = [(uuid.uuid4(), key) for key in KEYS]

    gone = await delete_files(storage, rows)

    assert gone == [rows[0][0], rows[2][0], rows[3][0]]
