"""The admin's Config screen (API.md §19 `config.*`)."""

from fastapi import APIRouter, Depends

from app.api.deps import CurrentUser, MetaServiceDep, admin_limit, require_perm
from app.schemas.meta import AdminConfig, ConfigKey, ConfigUpdate

router = APIRouter(prefix="/api/v1/admin/config", tags=["admin"])


@router.get("", dependencies=[Depends(require_perm("config", "view")), admin_limit])
async def get_config(meta: MetaServiceDep) -> AdminConfig:
    return await meta.admin_config()


@router.patch("/{key}", dependencies=[Depends(require_perm("config", "edit")), admin_limit])
async def set_config(
    key: ConfigKey, body: ConfigUpdate, meta: MetaServiceDep, caller: CurrentUser
) -> AdminConfig:
    """Saves one key's whole value; the next request in this process uses it, other processes within 60 s."""
    return await meta.set_config(caller.user, caller.role, key, body.value)
