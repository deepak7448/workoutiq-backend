"""The admin's Foods screen (API.md §19 `foods.*`)."""

from fastapi import APIRouter

from app.api.deps import AdminContentServiceDep, CurrentUser, Page, PathKey, admin_access
from app.core.pagination import CataloguePage
from app.schemas.admin_content import FoodInput
from app.schemas.catalogue import Food

router = APIRouter(prefix="/api/v1/admin/foods", tags=["admin"])


@router.get("", dependencies=admin_access("nutrition", "view"))
async def list_foods(content: AdminContentServiceDep, page: Page) -> CataloguePage[Food]:
    return await content.foods(page)


@router.get("/{food_id}", dependencies=admin_access("nutrition", "view"))
async def get_food(food_id: PathKey, content: AdminContentServiceDep) -> Food:
    return await content.food(food_id)


@router.post("", status_code=201, dependencies=admin_access("nutrition", "create"))
async def create_food(body: FoodInput, content: AdminContentServiceDep, caller: CurrentUser) -> Food:
    """Values are estimates (`estimate: true`)."""
    return await content.create_food(caller, body)


@router.put("/{food_id}", dependencies=admin_access("nutrition", "edit"))
async def update_food(
    food_id: PathKey, body: FoodInput, content: AdminContentServiceDep, caller: CurrentUser
) -> Food:
    """A serving someone logged keeps its id: leaving it out is 409 `in_use` with `details.portions`."""
    return await content.update_food(caller, food_id, body)


@router.delete("/{food_id}", status_code=204, dependencies=admin_access("nutrition", "delete"))
async def delete_food(food_id: PathKey, content: AdminContentServiceDep, caller: CurrentUser) -> None:
    """409 `featured`. Kept out of sight (archived) while logged or in a meal plan."""
    await content.delete_food(caller, food_id)
