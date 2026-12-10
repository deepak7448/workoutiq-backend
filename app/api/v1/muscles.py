from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response

from app.api.caching import catalog_response
from app.api.deps import CatalogueServiceDep, Page, rate_limit
from app.schemas import catalogue as out

router = APIRouter(
    prefix="/api/v1", tags=["catalogue"], dependencies=[Depends(rate_limit("catalogue", 300, 60))]
)


@router.get("/muscle-groups", response_model=list[out.MuscleGroup])
async def muscle_groups(request: Request, catalogue: CatalogueServiceDep) -> Response:
    return await catalog_response(request, catalogue, catalogue.muscle_groups)


@router.get("/muscles", response_model=out.Page[out.Muscle])
async def muscles(
    request: Request,
    catalogue: CatalogueServiceDep,
    filters: Annotated[out.MuscleFilters, Query()],
    page: Page,
) -> Response:
    return await catalog_response(request, catalogue, lambda lang: catalogue.muscles(filters, page, lang))


@router.get("/muscles/{muscle_id}", response_model=out.MuscleDetail)
async def muscle(muscle_id: str, request: Request, catalogue: CatalogueServiceDep) -> Response:
    return await catalog_response(request, catalogue, lambda lang: catalogue.muscle(muscle_id, lang))


@router.get("/muscles/{muscle_id}/exercises", response_model=out.Page[out.MuscleExercise])
async def muscle_exercises(
    muscle_id: str,
    request: Request,
    catalogue: CatalogueServiceDep,
    page: Page,
    role: Literal["primary", "secondary"] | None = None,
) -> Response:
    return await catalog_response(
        request, catalogue, lambda lang: catalogue.muscle_exercises(muscle_id, role, page, lang)
    )
