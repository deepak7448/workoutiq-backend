"""A person's own exercises and foods (API.md §7a, §10a): synced like routines, by the phone's id."""

import uuid

from fastapi import APIRouter, Depends, Response

from app.api.deps import (
    CurrentUser,
    NutritionServiceDep,
    OwnExercisesServiceDep,
    current_user,
    personal_reads,
    sync_limit,
)
from app.schemas.nutrition import OwnFood, OwnFoodUpload
from app.schemas.own_exercises import OwnExercise, OwnExerciseUpload

router = APIRouter(prefix="/api/v1/me", tags=["own items"], dependencies=[Depends(current_user)])


@router.get("/exercises", dependencies=[personal_reads])
async def list_own_exercises(caller: CurrentUser, own: OwnExercisesServiceDep) -> list[OwnExercise]:
    """Oldest first, deleted ones a workout or routine still names included (`deleted: true`)."""
    return await own.own_exercises(caller.user.id)


@router.put(
    "/exercises/{client_uuid}",
    responses={201: {"model": OwnExercise, "description": "Created"}},
    dependencies=[sync_limit],
)
async def save_own_exercise(
    client_uuid: uuid.UUID,
    body: OwnExerciseUpload,
    caller: CurrentUser,
    own: OwnExercisesServiceDep,
    response: Response,
) -> OwnExercise:
    """Create (201) or replace (200) by the phone's id. Past `own_items.max_exercises` → 422 `too_large` on
    `exercises`; replacing a kept one always works."""
    exercise, created = await own.save(caller.user.id, client_uuid, body)
    response.status_code = 201 if created else 200
    return exercise


@router.delete("/exercises/{client_uuid}", status_code=204, dependencies=[sync_limit])
async def delete_own_exercise(
    client_uuid: uuid.UUID, caller: CurrentUser, own: OwnExercisesServiceDep
) -> None:
    """204 also when already gone."""
    await own.delete(caller.user.id, client_uuid)


@router.get("/foods", dependencies=[personal_reads])
async def list_own_foods(caller: CurrentUser, nutrition: NutritionServiceDep) -> list[OwnFood]:
    """Oldest first, deleted ones the food log still names included (`deleted: true`)."""
    return await nutrition.own_foods(caller.user.id)


@router.put(
    "/foods/{client_uuid}",
    responses={201: {"model": OwnFood, "description": "Created"}},
    dependencies=[sync_limit],
)
async def save_own_food(
    client_uuid: uuid.UUID,
    body: OwnFoodUpload,
    caller: CurrentUser,
    nutrition: NutritionServiceDep,
    response: Response,
) -> OwnFood:
    """Create (201) or replace (200) by the phone's id. Past `own_items.max_foods` → 422 `too_large` on
    `foods`; replacing a kept one always works."""
    food, created = await nutrition.save_own_food(caller.user.id, client_uuid, body)
    response.status_code = 201 if created else 200
    return food


@router.delete("/foods/{client_uuid}", status_code=204, dependencies=[sync_limit])
async def delete_own_food(
    client_uuid: uuid.UUID, caller: CurrentUser, nutrition: NutritionServiceDep
) -> None:
    """204 also when already gone."""
    await nutrition.delete_own_food(caller.user.id, client_uuid)
