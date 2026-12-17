from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response

from app.api.caching import catalog_response
from app.api.deps import (
    CatalogueServiceDep,
    ClientId,
    CurrentUser,
    IdempotencyKey,
    NutritionServiceDep,
    Page,
    PathKey,
    RedisDep,
    current_user,
    personal_reads,
    rate_limit,
    sync_limit,
)
from app.api.idempotency import remember_key, stored_status
from app.core.instants import LoggedDay
from app.core.pagination import CataloguePage, KeysetPage, KeysetParams
from app.schemas import catalogue as out
from app.schemas.nutrition import (
    LoggedMeal,
    MealEdit,
    MealList,
    MealUpload,
    NutritionSummary,
    WaterDay,
    WaterUpdate,
)

router = APIRouter(
    prefix="/api/v1/nutrition", tags=["nutrition"], dependencies=[Depends(rate_limit("catalogue", 300, 60))]
)


@router.get("/foods", response_model=CataloguePage[out.Food])
async def foods(
    request: Request,
    catalogue: CatalogueServiceDep,
    filters: Annotated[out.FoodFilters, Query()],
    page: Page,
) -> Response:
    """Values per 100 g and per portion are estimates (`estimate: true`)."""
    return await catalog_response(
        request,
        catalogue,
        lambda lang: catalogue.foods(filters, page, lang),
        (filters, page.limit, page.offset),
        cache=filters.q is None,
    )


@router.get("/foods/{food_id}", response_model=out.Food)
async def food(food_id: PathKey, request: Request, catalogue: CatalogueServiceDep) -> Response:
    return await catalog_response(request, catalogue, lambda lang: catalogue.food(food_id, lang))


@router.get("/meal-plans", response_model=list[out.MealPlan])
async def meal_plans(request: Request, catalogue: CatalogueServiceDep) -> Response:
    """Sample days, not prescriptions; free for everyone (DECISIONS D-19 proposal)."""
    return await catalog_response(request, catalogue, catalogue.meal_plans)


# The person's food and water logs (API.md §10). Amounts are estimates.
log_router = APIRouter(prefix="/api/v1/nutrition", tags=["food log"], dependencies=[Depends(current_user)])
OneDay = Annotated[LoggedDay | None, Query(alias="date")]
FromDay = Annotated[LoggedDay | None, Query(alias="from")]
ToDay = Annotated[LoggedDay | None, Query(alias="to")]
LogPage = Annotated[KeysetParams, Depends()]


@log_router.get("/meals", dependencies=[personal_reads])
async def list_meals(
    caller: CurrentUser,
    nutrition: NutritionServiceDep,
    page: LogPage,
    on: OneDay = None,
    start: FromDay = None,
    end: ToDay = None,
) -> MealList | KeysetPage[LoggedMeal]:
    """`?date=` or `?from=&to=` (inclusive, at most 31 days), with each day's totals. Without dates: the whole
    log, newest first, in pages (`limit` and `cursor` only count there)."""
    if on is None and start is None and end is None:
        return await nutrition.meal_page(caller.user.id, page)
    return await nutrition.meals(caller.user.id, on, start, end)


@log_router.post(
    "/meals",
    status_code=201,
    responses={200: {"model": LoggedMeal, "description": "Already logged: the entry as stored"}},
    dependencies=[sync_limit],
)
async def log_meal(
    body: MealUpload,
    idempotency_key: IdempotencyKey,
    caller: CurrentUser,
    nutrition: NutritionServiceDep,
    redis: RedisDep,
    response: Response,
) -> LoggedMeal:
    """Its `client_id` already logged → 200 with the entry as stored (unchanged). A replay (same key and
    body) writes nothing and answers the first status."""
    body_json = body.model_dump_json()
    status = await stored_status(redis, caller.user.id, "meals", idempotency_key, body_json)
    if status is not None and (stored := await nutrition.meal(caller.user.id, body.client_id)):
        response.status_code = status
        return stored
    meal, created = await nutrition.save_meal(caller.user.id, body.client_id, body, replace=False)
    response.status_code = 201 if created else 200
    await remember_key(redis, caller.user.id, "meals", idempotency_key, body_json, response.status_code)
    return meal


@log_router.put(
    "/meals/{client_id}",
    responses={201: {"model": LoggedMeal, "description": "Created"}},
    dependencies=[sync_limit],
)
async def edit_meal(
    client_id: ClientId,
    body: MealEdit,
    caller: CurrentUser,
    nutrition: NutritionServiceDep,
    response: Response,
) -> LoggedMeal:
    """Replaces the entry (or creates it, 201, if the phone's POST never arrived)."""
    meal, created = await nutrition.save_meal(caller.user.id, client_id, body, replace=True)
    response.status_code = 201 if created else 200
    return meal


@log_router.delete("/meals/{client_id}", status_code=204, dependencies=[sync_limit])
async def delete_meal(client_id: ClientId, caller: CurrentUser, nutrition: NutritionServiceDep) -> None:
    """204 also when already gone."""
    await nutrition.delete_meal(caller.user.id, client_id)


@log_router.get("/water", dependencies=[personal_reads])
async def list_water(
    caller: CurrentUser,
    nutrition: NutritionServiceDep,
    page: LogPage,
    start: FromDay = None,
    end: ToDay = None,
) -> list[WaterDay] | KeysetPage[WaterDay]:
    """Days with a log, `?from=&to=` (inclusive, at most 366 days). Without dates: the whole log, newest
    first, in pages (`limit` and `cursor` only count there)."""
    if start is None and end is None:
        return await nutrition.water_page(caller.user.id, page)
    return await nutrition.water(caller.user.id, start, end)


@log_router.put("/water/{day}", dependencies=[sync_limit])
async def set_water(
    day: Annotated[LoggedDay, Path()], body: WaterUpdate, caller: CurrentUser, nutrition: NutritionServiceDep
) -> WaterDay:
    return await nutrition.save_water(caller.user.id, day, body.glass_ml, body.glasses)


@log_router.get("/summary", dependencies=[personal_reads])
async def summary(
    day: Annotated[LoggedDay, Query(alias="date")], caller: CurrentUser, nutrition: NutritionServiceDep
) -> NutritionSummary:
    """The day's totals (estimates) and water."""
    return await nutrition.summary(caller.user.id, day)
