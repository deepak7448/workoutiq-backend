import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.models.configuration import ConfigKey, Configuration


async def saved_values(session: AsyncSession) -> dict[ConfigKey, Any]:
    """Every saved row (a handful of small ones) in one query, as stored. The service checks each value
    against its type, because a bad one falls back to the default instead of failing. Only known keys: a
    removed key's row stays until its migration runs, after the deploy (DEPLOY.md: expand, then contract)."""
    rows = await session.execute(
        select(Configuration.key, Configuration.value).where(Configuration.key.in_(list(ConfigKey)))
    )
    return {ConfigKey(key): value for key, value in rows}


async def saved_for_update(session: AsyncSession, key: ConfigKey) -> Any | None:
    """The saved value (None: no row), locked until commit so two admins' edits of a key queue up."""
    query = select(Configuration.value).where(Configuration.key == key).with_for_update()
    return await session.scalar(query)


async def save(session: AsyncSession, key: ConfigKey, value: Any, updated_by: uuid.UUID | None) -> None:
    statement = insert(Configuration).values(key=key, value=value, updated_by=updated_by)
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=[Configuration.key],
            set_={"value": statement.excluded.value, "updated_by": updated_by, "updated_at": func.now()},
        )
    )


async def add_missing(conn: AsyncConnection, defaults: dict[ConfigKey, Any]) -> None:
    """One INSERT for every key without a row; a saved value is never touched, so any number of processes
    can run it at once."""
    rows = [{"key": key, "value": value} for key, value in defaults.items()]
    await conn.execute(insert(Configuration).values(rows).on_conflict_do_nothing(index_elements=["key"]))
