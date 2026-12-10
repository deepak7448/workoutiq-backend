"""Catalogue lists: `?limit=&cursor=` → `{items, next_cursor, total}` (ARCHITECTURE §14).

The catalogue is small and only changes with a new catalogue version (which changes every ETag), so the
opaque cursor is an offset; growing personal lists (phase 3) use keyset cursors instead."""

import base64
import binascii
from dataclasses import dataclass

from app.core.errors import field_error
from app.core.messages import FieldError

DEFAULT_LIMIT = 50
CATALOGUE_MAX_LIMIT = 500


@dataclass(frozen=True)
class PageRequest:
    limit: int = DEFAULT_LIMIT
    offset: int = 0

    def next_cursor(self, total: int) -> str | None:
        next_offset = self.offset + self.limit
        return encode_cursor(next_offset) if next_offset < total else None


def encode_cursor(offset: int) -> str:
    return base64.urlsafe_b64encode(f"o:{offset}".encode()).decode().rstrip("=")


def decode_cursor(cursor: str) -> int:
    try:
        text = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        prefix, _, offset = text.partition(":")
        if prefix == "o" and offset.isdigit():
            return int(offset)
    except (binascii.Error, UnicodeDecodeError):
        pass
    raise field_error("cursor", FieldError.FIELD_INVALID)
