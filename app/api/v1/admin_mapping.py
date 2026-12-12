"""The admin's exercise-to-muscle mapping (API.md §19 `mapping.*`)."""

from fastapi import APIRouter

from app.api.deps import AdminContentServiceDep, CurrentUser, PathKey, admin_access
from app.schemas.admin_content import Mapping, MuscleExercises

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])


@router.get("/mapping/{exercise_id}", dependencies=admin_access("mapping", "view"))
async def get_mapping(exercise_id: PathKey, content: AdminContentServiceDep) -> Mapping:
    return await content.mapping(exercise_id)


@router.put("/mapping/{exercise_id}", dependencies=admin_access("mapping", "edit"))
async def save_mapping(
    exercise_id: PathKey, body: Mapping, content: AdminContentServiceDep, caller: CurrentUser
) -> Mapping:
    """At least one primary, each muscle once, known muscles only (422 `primary` / `secondary`)."""
    return await content.save_mapping(caller, exercise_id, body)


@router.get("/muscles/{muscle_id}/exercises", dependencies=admin_access("mapping", "view"))
async def exercises_for(muscle_id: PathKey, content: AdminContentServiceDep) -> MuscleExercises:
    return await content.exercises_for(muscle_id)
