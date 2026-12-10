from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response

from app.api.caching import catalog_response
from app.api.deps import CatalogueServiceDep, Page, rate_limit
from app.schemas import catalogue as out

router = APIRouter(
    prefix="/api/v1/nutrition", tags=["nutrition"], dependencies=[Depends(rate_limit("catalogue", 300, 60))]
)


@router.get("/foods", response_model=out.Page[out.Food])
async def foods(
    request: Request,
    catalogue: CatalogueServiceDep,
    filters: Annotated[out.FoodFilters, Query()],
    page: Page,
) -> Response:
    """Values per 100 g and per portion are estimates (`estimate: true`)."""
    return await catalog_response(request, catalogue, lambda lang: catalogue.foods(filters, page, lang))


@router.get("/foods/{food_id}", response_model=out.Food)
async def food(food_id: str, request: Request, catalogue: CatalogueServiceDep) -> Response:
    return await catalog_response(request, catalogue, lambda lang: catalogue.food(food_id, lang))


@router.get("/meal-plans", response_model=list[out.MealPlan])
async def meal_plans(request: Request, catalogue: CatalogueServiceDep) -> Response:
    """Sample days, not prescriptions; free for everyone (DECISIONS D-19 proposal)."""
    return await catalog_response(request, catalogue, catalogue.meal_plans)
