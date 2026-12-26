"""The admin's Foods screen (API.md §19 `foods.*`)."""

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import AdminContentServiceDep, CurrentUser, PathKey, admin_access
from app.core.pagination import AdminPage
from app.schemas.admin_content import FoodInput, FoodList, FoodsSummary
from app.schemas.catalogue import Food

router = APIRouter(prefix="/api/v1/admin/foods", tags=["admin"])


@router.get("", dependencies=admin_access("nutrition", "view"))
async def list_foods(content: AdminContentServiceDep, query: Annotated[FoodList, Query()]) -> AdminPage[Food]:
    """By name unless sorted."""
    return await content.foods(query)


@router.get("/summary", dependencies=admin_access("nutrition", "view"))  # before `/{food_id}`
async def foods_summary(content: AdminContentServiceDep) -> FoodsSummary:
    return await content.foods_summary()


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
