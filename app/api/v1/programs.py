from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response

from app.api.caching import catalog_response
from app.api.deps import CatalogueServiceDep, OptionalUser, Page, PathKey, rate_limit
from app.core.pagination import CataloguePage
from app.schemas import catalogue as out

router = APIRouter(
    prefix="/api/v1/programs", tags=["programs"], dependencies=[Depends(rate_limit("catalogue", 300, 60))]
)


@router.get("", response_model=CataloguePage[out.ProgramCard])
async def programs(
    request: Request,
    catalogue: CatalogueServiceDep,
    filters: Annotated[out.ProgramFilters, Query()],
    page: Page,
) -> Response:
    """Premium programs are listed for everyone, marked `access: premium`."""
    return await catalog_response(
        request,
        catalogue,
        lambda lang: catalogue.programs(filters, page, lang),
        (filters, page.limit, page.offset),
    )


@router.get("/{program_id}", response_model=out.Program)
async def program(
    program_id: PathKey, request: Request, catalogue: CatalogueServiceDep, caller: OptionalUser
) -> Response:
    premium = await catalogue.check_program_access(program_id, caller)
    return await catalog_response(
        request, catalogue, lambda lang: catalogue.program(program_id, lang), private=premium
    )
