"""The admin's Featured screen (API.md §19 `featured.*`)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import AdminContentServiceDep, CurrentUser, admin_access
from app.core.pagination import AdminPage
from app.schemas.admin_content import FeaturedEntry, FeaturedInput, FeaturedList, FeaturedRestore, FeaturedRow

router = APIRouter(prefix="/api/v1/admin/featured", tags=["admin"])


@router.get("", dependencies=admin_access("featured", "view"))
async def list_featured(
    content: AdminContentServiceDep, query: Annotated[FeaturedList, Query()]
) -> AdminPage[FeaturedRow]:
    """By slot, newest start first; `slot` and `item_id` narrow it (is this item featured?)."""
    return await content.featured(query)


@router.post("", status_code=201, dependencies=admin_access("featured", "create"))
async def create_featured(
    body: FeaturedInput, content: AdminContentServiceDep, caller: CurrentUser
) -> FeaturedEntry:
    """A published item (422 `item_id`); dates inclusive and free in the slot (409 `overlap`, with the
    clashing entry and its item's name in `details.featured`)."""
    return await content.create_featured(caller, body)


@router.put("/{item_id}", dependencies=admin_access("featured", "edit"))
async def update_featured(
    item_id: uuid.UUID, body: FeaturedInput, content: AdminContentServiceDep, caller: CurrentUser
) -> FeaturedEntry:
    return await content.update_featured(caller, item_id, body)


@router.delete("/{item_id}", dependencies=admin_access("featured", "delete"))
async def remove_featured(
    item_id: uuid.UUID, content: AdminContentServiceDep, caller: CurrentUser
) -> FeaturedEntry:
    """Answers the removed entry, for the admin's Undo."""
    return await content.remove_featured(caller, item_id)


@router.post("/{item_id}/restore", status_code=201, dependencies=admin_access("featured", "create"))
async def restore_featured(
    item_id: uuid.UUID, body: FeaturedRestore, content: AdminContentServiceDep, caller: CurrentUser
) -> FeaturedEntry:
    """Undo of a removal: the removed entry as `DELETE` answered it, back under the path's id; 409
    `undo_clash` when its dates were taken meanwhile."""
    return await content.restore_featured(caller, item_id, body)
