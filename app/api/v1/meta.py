from fastapi import APIRouter, Depends, Request, Response

from app.api.deps import CatalogueServiceDep, MetaServiceDep, rate_limit
from app.schemas.catalogue import CatalogMeta
from app.schemas.meta import AppConfig

router = APIRouter(prefix="/api/v1/meta", tags=["meta"])


@router.get("/app-config", dependencies=[Depends(rate_limit("public", 300, 60))])
async def app_config(meta: MetaServiceDep, request: Request, response: Response) -> AppConfig:
    # Public and the same for everyone; phones and proxies may cache it for a minute (ARCHITECTURE §15).
    response.headers["Cache-Control"] = "public, max-age=60"
    return await meta.app_config(google_login=request.app.state.google_id is not None)


@router.get("/catalog", dependencies=[Depends(rate_limit("public", 300, 60))])
async def catalog(catalogue: CatalogueServiceDep, response: Response) -> CatalogMeta:
    """The phone checks this before refreshing its bundled catalogue copy."""
    response.headers["Cache-Control"] = "public, max-age=60"
    return await catalogue.meta()
