"""S3Storage.delete against a recording client: S3 takes at most 1000 keys per call and reports refused keys
in a 200 answer, which must not pass as deleted."""

from typing import Any

import pytest

from app.clients.storage import DeleteFailed, S3Storage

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
