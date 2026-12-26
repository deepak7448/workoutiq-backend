"""Paged lists with fastapi-pagination, in our documented shape (ARCHITECTURE §14, API.md §1):
`?limit=&cursor=` → `{items, next_cursor}` (+ `total` on the catalogue).

- Growing personal lists (history): keyset pages (fastapi-pagination's cursor flow on sqlakeyset), no COUNT.
- The catalogue: small, and only changes with a new catalogue version (which changes every ETag), so
  limit/offset with a total; its opaque cursor carries the offset.
- Admin lists: filtered and sorted on the server, with the total; keyset on (sort value, id) where they grow
  (people, audit, reports, subscriptions), offset on the catalogue's.

A bad cursor is a 422 on the `cursor` field, never a 500: everything taken from it is checked here.
"""

import base64
import hashlib
import json
import re
import uuid
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any, Self

from fastapi import Query
from fastapi_pagination.bases import AbstractPage, AbstractParams, CursorRawParams, RawParams
from fastapi_pagination.types import Cursor
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator
from sqlakeyset import BadBookmark, serialize_bookmark, unserialize_bookmark
from sqlakeyset.types import Marker

from app.core.errors import field_error
from app.core.instants import day_in_range, instant_in_range
from app.core.messages import FieldError

DEFAULT_LIMIT = 50
# The admin's table page (user 2026-12-25): the first 25 rows, then the next 25 on request.
ADMIN_PAGE_SIZE = 25
CATALOGUE_MAX_LIMIT = 500
PERSONAL_MAX_LIMIT = 200
# `GET /v1/workouts?include=sets`: whole workouts, so a shorter page.
FULL_WORKOUTS_MAX_LIMIT = 50
# Real cursors are far shorter; this keeps a junk one from being decoded at all.
CURSOR_MAX_LENGTH = 200
# An admin cursor also carries the last row's sort value (a name or an email), so it may be longer.
ADMIN_CURSOR_MAX_LENGTH = 1000
# The furthest page number an offset-paged admin list jumps to (500 rows a page: 5 million rows in).
ADMIN_MAX_PAGE = 10_000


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


# --- admin lists: filtered and sorted on the server, a table page at a time ---


def sort_value(value: Any, kind: type) -> Any:
    """A sort value read back from a cursor, so only the sort column's type reaches the query."""
    if kind is datetime:
        at = datetime.fromisoformat(value) if isinstance(value, str) else None
        # A crafted far-off time would overflow in the database driver.
        if at is not None and at.tzinfo is not None and instant_in_range(at):
            return at
    elif type(value) is kind and kind in (str, int, bool):  # type(): True is an int too
        return value
    raise ValueError(value)


def cursor_value(value: Any) -> Any:
    return value.isoformat() if isinstance(value, datetime) else value


class AdminListParams(BaseModel):
    """The page of an admin list. Subclasses (app/schemas) add the list's filters and, where its table sorts,
    `sort` + `order`. A cursor names the list it came from (every parameter but `limit` and `cursor`), so one
    used with other filters or another sort is 422 on `cursor`, never a page from a different order."""

    limit: int = Field(ADMIN_PAGE_SIZE, ge=1, le=CATALOGUE_MAX_LIMIT)
    cursor: str | None = Field(None, max_length=ADMIN_CURSOR_MAX_LENGTH)
    # Not a query parameter: what the cursor holds after the list key (an offset, or a sort value and an id).
    _place: list[Any] = PrivateAttr(default_factory=list)

    @model_validator(mode="after")
    def read_cursor(self) -> Self:
        if self.cursor:
            try:
                key, *place = json.loads(from_text(self.cursor))
            except (ValueError, TypeError):
                raise bad_cursor() from None
            if key != self.list_key() or not place:
                raise bad_cursor()
            self._place = place
        return self

    def list_key(self) -> str:
        # `page` (AdminOffsetParams) names a place in the list, as the cursor does, not the list itself.
        text = self.model_dump_json(exclude={"limit", "cursor", "page"})
        return hashlib.sha256(text.encode()).hexdigest()[:16]

    def cursor_for(self, *place: Any) -> str:
        return to_text(json.dumps([self.list_key(), *place], separators=(",", ":")).encode())

    def after(self, kind: type) -> tuple[Any, uuid.UUID] | None:
        """For keyset lists: the last row's sort value (of type `kind`) and id, or None on the first page."""
        if not self._place:
            return None
        if len(self._place) != 2 or not isinstance(self._place[1], str):
            raise bad_cursor()
        value, row_id = self._place
        try:
            return sort_value(value, kind), uuid.UUID(row_id)
        except ValueError:
            raise bad_cursor() from None

    @property
    def offset(self) -> int:
        """For the small catalogue lists, which page by offset."""
        if not self._place:
            return 0
        offset = self._place[0]
        # bool is an int too; the upper bound keeps a query from skipping billions of rows.
        if len(self._place) != 1 or type(offset) is not int or not 0 <= offset < 10_000_000:
            raise bad_cursor()
        return offset


class AdminOffsetParams(AdminListParams):
    """The catalogue's lists, paged by offset, can also jump to a page: `page` N (from 1) is the rows after
    the first (N - 1) * `limit`. Sent with a cursor → 422 on `page`. Its next cursor is good for the same
    query, as any other."""

    page: int | None = Field(None, ge=1, le=ADMIN_MAX_PAGE)

    @model_validator(mode="after")
    def page_or_cursor(self) -> Self:
        if self.page is not None and self.cursor:
            raise field_error("page", FieldError.FIELD_INVALID)
        return self

    @property
    def offset(self) -> int:
        if self.page is not None:
            return (self.page - 1) * self.limit
        return super().offset


class AdminPage[T](BaseModel):
    # Repositories fill it with database rows; services with the API's objects.
    model_config = ConfigDict(arbitrary_types_allowed=True)

    items: Sequence[T]
    next_cursor: str | None
    # Every row matching the filters, not only this page's.
    total: int

    def with_items[U](self, items: Sequence[U]) -> "AdminPage[U]":
        """The same page with its rows turned into the API's objects."""
        return AdminPage[U](items=items, next_cursor=self.next_cursor, total=self.total)
