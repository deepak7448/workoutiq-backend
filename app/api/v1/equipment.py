from fastapi import APIRouter, Depends, Request, Response

from app.api.caching import catalog_response
from app.api.deps import CatalogueServiceDep, rate_limit
from app.schemas import catalogue as out

router = APIRouter(
    prefix="/api/v1", tags=["catalogue"], dependencies=[Depends(rate_limit("catalogue", 300, 60))]
)


@router.get("/equipment", response_model=list[out.Equipment])
async def equipment(request: Request, catalogue: CatalogueServiceDep) -> Response:
    return await catalog_response(request, catalogue, catalogue.equipment)


@router.get("/workout-categories", response_model=list[out.WorkoutCategory])
async def workout_categories(request: Request, catalogue: CatalogueServiceDep) -> Response:
    return await catalog_response(request, catalogue, catalogue.workout_categories)
