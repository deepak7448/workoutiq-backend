from collections.abc import AsyncIterable


async def read_capped(chunks: AsyncIterable[bytes], max_bytes: int) -> bytes | None:
    """A request's or response's body, or None once it passes `max_bytes` (read no further)."""
    data = bytearray()
    async for chunk in chunks:
        data += chunk
        if len(data) > max_bytes:
            return None
    return bytes(data)
