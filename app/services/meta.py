from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories import app_config
from app.schemas.meta import AppConfig


class MetaService:
    def __init__(self, session: AsyncSession, defaults: dict[str, Any]) -> None:
        self.session = session
        # admin_demo.json `app_config`, read at startup; rows saved by the admin (phase 9) win.
        self.defaults = defaults

    async def app_config(self) -> AppConfig:
        keys = list(AppConfig.model_fields)
        saved = await app_config.get_values(self.session, keys)
        return AppConfig.model_validate({key: saved.get(key, self.defaults.get(key)) for key in keys})
