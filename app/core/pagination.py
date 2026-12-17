"""Paged lists with fastapi-pagination, in our documented shape (ARCHITECTURE §14, API.md §1):
`?limit=&cursor=` → `{items, next_cursor}` (+ `total` on the catalogue).

- Growing personal lists (history): keyset pages (fastapi-pagination's cursor flow on sqlakeyset), no COUNT.
- The catalogue: small, and only changes with a new catalogue version (which changes every ETag), so
  limit/offset with a total; its opaque cursor carries the offset.

A bad cursor is a 422 on the `cursor` field, never a 500: everything taken from it is checked here.
"""

import base64
import re
import uuid
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any, Self

from fastapi import Query
from fastapi_pagination.bases import AbstractPage, AbstractParams, CursorRawParams, RawParams
from fastapi_pagination.types import Cursor
from pydantic import BaseModel, PrivateAttr, model_validator
from sqlakeyset import BadBookmark, serialize_bookmark, unserialize_bookmark
from sqlakeyset.types import Marker

from app.core.errors import field_error
from app.core.instants import day_in_range, instant_in_range
from app.core.messages import FieldError

DEFAULT_LIMIT = 50
CATALOGUE_MAX_LIMIT = 500
PERSONAL_MAX_LIMIT = 200
# `GET /v1/workouts?include=sets`: whole workouts, so a shorter page.
FULL_WORKOUTS_MAX_LIMIT = 50
# Real cursors are far shorter; this keeps a junk one from being decoded at all.
CURSOR_MAX_LENGTH = 200


def bad_cursor() -> Exception:
    return field_error("cursor", FieldError.FIELD_INVALID)


def to_text(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def from_text(cursor: str) -> str:
    # ValueError covers bad base64 (binascii.Error), bytes that aren't UTF-8 (UnicodeDecodeError) and a cursor
    # with non-ASCII characters, which b64decode refuses with a plain ValueError (found by Schemathesis, phase
    # 11). Raised inside the params model, that would surface as a 500.
    try:
        return base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
    except ValueError:
        raise bad_cursor() from None


# --- the catalogue: limit/offset ---


def encode_offset(offset: int) -> str:
    return to_text(f"o:{offset}".encode())


def decode_offset(cursor: str) -> int:
    prefix, _, offset = from_text(cursor).partition(":")
    # ASCII digits only (`isdigit` also takes "²"), and few enough that no query can be asked to skip
    # billions of rows.
    if prefix == "o" and re.fullmatch(r"[0-9]{1,7}", offset):
        return int(offset)
    raise bad_cursor()


class CatalogueParams(BaseModel, AbstractParams):
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=CATALOGUE_MAX_LIMIT)
    cursor: str | None = Query(None, max_length=CURSOR_MAX_LENGTH)
    # Not a query parameter: the checked offset, also what the ETag uses (so equal pages share one).
    _offset: int = PrivateAttr(0)

    @model_validator(mode="after")
    def read_cursor(self) -> Self:
        self._offset = decode_offset(self.cursor) if self.cursor else 0
        return self

    @property
    def offset(self) -> int:
        return self._offset

    def to_raw_params(self) -> RawParams:
        return RawParams(limit=self.limit, offset=self.offset)


class CataloguePage[T](AbstractPage[T]):
    items: Sequence[T]
    next_cursor: str | None
    total: int

    __params_type__ = CatalogueParams

    @classmethod
    def create(cls, items: Sequence[T], params: AbstractParams, **kwargs: Any) -> Self:
        assert isinstance(params, CatalogueParams)  # noqa: S101  (set by __params_type__)
        total: int = kwargs["total"]
        next_offset = params.offset + params.limit
        return cls(
            items=items, next_cursor=encode_offset(next_offset) if next_offset < total else None, total=total
        )


# --- personal lists: keyset on (time, id), newest first ---


def check_bookmark(bookmark: str) -> str:
    """sqlakeyset's bookmark (">" + the last row's sort values). Only (aware time or day, uuid) pairs get to
    the query, so a crafted one can't send another type to the database."""
    try:
        marker = unserialize_bookmark(bookmark)
    except BadBookmark:
        raise bad_cursor() from None
    match marker.place:
        case (datetime() as at, uuid.UUID()) if at.tzinfo is not None and not marker.backwards:
            # A crafted far-off time would overflow in the database driver.
            if instant_in_range(at):
                return bookmark
        case (date() as day, uuid.UUID()) if not isinstance(day, datetime) and not marker.backwards:
            if day_in_range(day):
                return bookmark
    raise bad_cursor()


def cursor_after(*place: datetime | date | uuid.UUID) -> str:
    """The cursor for the rows after the one with these sort values, for a page that ends early."""
    return to_text(serialize_bookmark(Marker(place, False)).encode())


class KeysetParams(BaseModel, AbstractParams):
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=PERSONAL_MAX_LIMIT)
    cursor: str | None = Query(None, max_length=CURSOR_MAX_LENGTH)

    def to_raw_params(self) -> CursorRawParams:
        bookmark = check_bookmark(from_text(self.cursor)) if self.cursor else None
        return CursorRawParams(cursor=bookmark, size=self.limit, include_total=False)


class KeysetPage[T](AbstractPage[T]):
    items: Sequence[T]
    next_cursor: str | None

    __params_type__ = KeysetParams

    @classmethod
    def create(
        cls, items: Sequence[T], params: AbstractParams, *, next_: Cursor | None = None, **_: Any
    ) -> Self:
        next_cursor = to_text(next_.encode() if isinstance(next_, str) else next_) if next_ else None
        return cls(items=items, next_cursor=next_cursor)


# --- admin lists that grow (users, audit): keyset like personal lists, with the total the admin shows ---


class AdminKeysetParams(KeysetParams):
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=CATALOGUE_MAX_LIMIT)
    # Unset what it inherits, so AdminKeysetPage below links itself to these params (bases.py line 134).
    __page_type__ = None

    def to_raw_params(self) -> CursorRawParams:
        raw = super().to_raw_params()
        raw.include_total = True
        return raw


class AdminKeysetPage[T](KeysetPage[T]):
    total: int

    __params_type__ = AdminKeysetParams

    @classmethod
    def create(
        cls, items: Sequence[T], params: AbstractParams, *, next_: Cursor | None = None, **kwargs: Any
    ) -> Self:
        page = KeysetPage.create(items, params, next_=next_)
        return cls(items=page.items, next_cursor=page.next_cursor, total=kwargs["total"])
