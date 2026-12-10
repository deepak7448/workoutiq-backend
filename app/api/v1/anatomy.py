from fastapi import APIRouter, Depends, Request, Response

from app.api.caching import catalog_response
from app.api.deps import CatalogueServiceDep, PathKey, rate_limit
from app.schemas import catalogue as out

router = APIRouter(
    prefix="/api/v1/anatomy", tags=["catalogue"], dependencies=[Depends(rate_limit("catalogue", 300, 60))]
)


@router.get("/models", response_model=list[out.AnatomyModel])
async def models(request: Request, catalogue: CatalogueServiceDep) -> Response:
    """The current version per body; the seed's are labelled `placeholder: true`."""
    return await catalog_response(request, catalogue, lambda _: catalogue.anatomy_models())


@router.get("/models/{model_id}", response_model=out.AnatomyModel)
async def model(model_id: PathKey, request: Request, catalogue: CatalogueServiceDep) -> Response:
    return await catalog_response(request, catalogue, lambda _: catalogue.anatomy_model(model_id))


@router.get("/models/{model_id}/structures", response_model=list[out.AnatomyStructure])
async def structures(model_id: PathKey, request: Request, catalogue: CatalogueServiceDep) -> Response:
    """The manifest: which mesh is which muscle."""
    return await catalog_response(request, catalogue, lambda _: catalogue.anatomy_structures(model_id))
