from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response

from app.api.caching import catalog_response
from app.api.deps import CatalogueServiceDep, Page, rate_limit
from app.schemas import catalogue as out

router = APIRouter(
    prefix="/api/v1/exercises", tags=["catalogue"], dependencies=[Depends(rate_limit("catalogue", 300, 60))]
)


@router.get("", response_model=out.Page[out.ExerciseCard])
async def exercises(
    request: Request,
    catalogue: CatalogueServiceDep,
    filters: Annotated[out.ExerciseFilters, Query()],
    page: Page,
) -> Response:
    return await catalog_response(request, catalogue, lambda lang: catalogue.exercises(filters, page, lang))


@router.get("/search", response_model=out.Page[out.ExerciseCard])
async def search(
    request: Request,
    catalogue: CatalogueServiceDep,
    q: Annotated[str, Query(min_length=1, max_length=80)],
    page: Page,
) -> Response:
    """The same engine as `GET /exercises?q=` (spec §23)."""
    filters = out.ExerciseFilters(q=q)
    return await catalog_response(request, catalogue, lambda lang: catalogue.exercises(filters, page, lang))


@router.get("/{exercise_id}", response_model=out.Exercise)
async def exercise(exercise_id: str, request: Request, catalogue: CatalogueServiceDep) -> Response:
    return await catalog_response(request, catalogue, lambda lang: catalogue.exercise(exercise_id, lang))
