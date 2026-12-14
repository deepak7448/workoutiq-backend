from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response

from app.api.caching import catalog_response
from app.api.deps import CatalogueServiceDep, rate_limit
from app.core.i18n import Language
from app.schemas import catalogue as out

router = APIRouter(
    prefix="/api/v1", tags=["catalogue"], dependencies=[Depends(rate_limit("catalogue", 300, 60))]
)


@router.get("/catalog", response_model=out.CatalogSnapshot)
async def snapshot(
    request: Request, catalogue: CatalogueServiceDep, lang: Annotated[Language | None, Query()] = None
) -> Response:
    """The whole published catalogue in one language, shaped like the phone's bundled seed files. Without
    `lang`, Accept-Language decides."""
    return await catalog_response(request, catalogue, catalogue.snapshot, lang=lang)
