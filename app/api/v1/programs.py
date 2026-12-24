from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response

from app.api.caching import catalog_response
from app.api.deps import (
    CatalogueServiceDep,
    ClientId,
    CurrentUser,
    OptionalUser,
    Page,
    PathKey,
    PathRef,
    RoutinesServiceDep,
    current_user,
    personal_reads,
    rate_limit,
    sync_limit,
)
from app.core.pagination import CataloguePage
from app.schemas import catalogue as out
from app.schemas.routines import CustomRoutine, RoutineUpload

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
        lambda: catalogue.programs(filters, page),
        (filters, page.limit, page.offset),
    )


@router.get("/{program_id}", response_model=out.Program)
async def program(
    program_id: PathKey, request: Request, catalogue: CatalogueServiceDep, caller: OptionalUser
) -> Response:
    premium = await catalogue.check_program_access(program_id, caller)
    return await catalog_response(request, catalogue, lambda: catalogue.program(program_id), private=premium)


# The person's own routines and favourite exercises (API.md §7).
me_router = APIRouter(prefix="/api/v1/me", tags=["me"], dependencies=[Depends(current_user)])


@me_router.get("/routines", dependencies=[personal_reads])
async def list_routines(caller: CurrentUser, routines: RoutinesServiceDep) -> list[CustomRoutine]:
    return await routines.routines(caller.user.id)


@me_router.put(
    "/routines/{client_id}",
    responses={201: {"model": CustomRoutine, "description": "Created"}},
    dependencies=[sync_limit],
)
async def save_routine(
    client_id: ClientId,
    body: RoutineUpload,
    caller: CurrentUser,
    routines: RoutinesServiceDep,
    response: Response,
) -> CustomRoutine:
    """Create (201) or replace (200) by the phone's id. While plan limits are on, a 4th routine on the free
    plan → 403 `premium_required` (DECISIONS D-19, D-24); replacing one always works."""
    routine, created = await routines.save(caller.user, client_id, body)
    response.status_code = 201 if created else 200
    return routine


@me_router.delete("/routines/{client_id}", status_code=204, dependencies=[sync_limit])
async def delete_routine(client_id: ClientId, caller: CurrentUser, routines: RoutinesServiceDep) -> None:
    """204 also when already gone."""
    await routines.delete(caller.user.id, client_id)


@me_router.get("/favorites", dependencies=[personal_reads])
async def list_favorites(caller: CurrentUser, routines: RoutinesServiceDep) -> list[str]:
    """Exercise ids, most recently added first."""
    return await routines.favorites(caller.user.id)


@me_router.put("/favorites/{exercise_id}", status_code=204, dependencies=[sync_limit])
async def add_favorite(exercise_id: PathRef, caller: CurrentUser, routines: RoutinesServiceDep) -> None:
    """Idempotent. A catalogue key or `custom:<uuid>`; an unknown one → 422 on `exercise_id`."""
    await routines.add_favorite(caller.user.id, exercise_id)


@me_router.delete("/favorites/{exercise_id}", status_code=204, dependencies=[sync_limit])
async def remove_favorite(exercise_id: PathRef, caller: CurrentUser, routines: RoutinesServiceDep) -> None:
    await routines.remove_favorite(caller.user.id, exercise_id)
