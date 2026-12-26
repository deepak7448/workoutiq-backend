"""One page of an admin list: the filtered query counted, ordered by an allow-listed sort with the id as the
tiebreak (same direction), then one page by keyset or by offset (AdminListParams, app/core/pagination.py)."""

from typing import Any

from sqlalchemy import Row, Select, func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.instants import EARLIEST
from app.core.pagination import AdminListParams, AdminPage, cursor_value

# "Never" in a date sort (a person who never used the app): keyset sorts can't hold NULL, and no date the app
# stores is earlier.
NEVER = EARLIEST


async def count(session: AsyncSession, query: Select[Any]) -> int:
    counted = select(func.count()).select_from(query.order_by(None).subquery())
    return (await session.execute(counted)).scalar_one()


def ordered(sort: Any, row_id: Any, descending: bool) -> list[Any]:
    return [sort.desc(), row_id.desc()] if descending else [sort.asc(), row_id.asc()]


async def keyset_page(
    session: AsyncSession,
    query: Select[Any],
    sort: Any,
    row_id: Any,
    params: AdminListParams,
    descending: bool,
) -> AdminPage[Row[Any]]:
    """`sort` must never be NULL (a row comparison with NULL matches nothing): coalesce nullable columns. Each
    row gets `sort_value` and `row_id` added, for the next cursor."""
    total = await count(session, query)
    after = params.after(sort.type.python_type)
    if after:
        here = tuple_(sort, row_id)
        query = query.where(here < tuple_(*after) if descending else here > tuple_(*after))
    query = (
        query.add_columns(sort.label("sort_value"), row_id.label("row_id"))
        .order_by(*ordered(sort, row_id, descending))
        .limit(params.limit + 1)
    )
    rows = (await session.execute(query)).all()
    if len(rows) <= params.limit:
        return AdminPage(items=rows, next_cursor=None, total=total)
    last = rows[params.limit - 1]
    next_cursor = params.cursor_for(cursor_value(last.sort_value), str(last.row_id))
    return AdminPage(items=rows[: params.limit], next_cursor=next_cursor, total=total)


async def offset_page[T](
    session: AsyncSession, query: Select[T], order: list[Any], params: AdminListParams
) -> AdminPage[T]:
    """For the catalogue's lists (a few hundred rows each)."""
    total = await count(session, query)
    rows = (await session.scalars(query.order_by(*order).offset(params.offset).limit(params.limit))).all()
    next_offset = params.offset + params.limit
    next_cursor = params.cursor_for(next_offset) if next_offset < total else None
    return AdminPage(items=rows, next_cursor=next_cursor, total=total)
