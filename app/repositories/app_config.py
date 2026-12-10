from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth import AppConfig


async def get_values(session: AsyncSession, keys: list[str]) -> dict[str, Any]:
    rows = await session.execute(select(AppConfig.key, AppConfig.value).where(AppConfig.key.in_(keys)))
    return {key: value for key, value in rows}
