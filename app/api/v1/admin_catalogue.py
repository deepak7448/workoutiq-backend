"""The admin's Exercises and Muscles screens (API.md §19 `exercises.*`, `muscles.*`)."""

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import AdminContentServiceDep, CurrentUser, Page, PathKey, admin_access
from app.core.pagination import CataloguePage
from app.schemas.admin_content import (
    AdminExercise,
    AdminMuscleGroup,
    ExerciseInput,
    ExerciseUsage,
    FilterByStatus,
    GroupName,
    MuscleInput,
    MuscleSummary,
    NewGroup,
)
from app.schemas.catalogue import Muscle

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])


# --- exercises ---


@router.get("/exercises", dependencies=admin_access("exercises", "view"))
async def list_exercises(
    content: AdminContentServiceDep, filters: Annotated[FilterByStatus, Query()], page: Page
) -> CataloguePage[AdminExercise]:
    """Drafts and published, by name. `muscle`: those mapping it in either role."""
    return await content.exercises(filters, page)


@router.get("/exercises/{exercise_id}", dependencies=admin_access("exercises", "view"))
async def get_exercise(exercise_id: PathKey, content: AdminContentServiceDep) -> AdminExercise:
    return await content.exercise(exercise_id)


@router.get("/exercises/{exercise_id}/usage", dependencies=admin_access("exercises", "view"))
async def exercise_usage(exercise_id: PathKey, content: AdminContentServiceDep) -> ExerciseUsage:
    return await content.usage(exercise_id)


@router.post("/exercises", status_code=201, dependencies=admin_access("exercises", "create"))
async def create_exercise(
    body: ExerciseInput, content: AdminContentServiceDep, caller: CurrentUser
) -> AdminExercise:
    """A draft; its id comes from the slug."""
    return await content.create_exercise(caller, body)


@router.put("/exercises/{exercise_id}", dependencies=admin_access("exercises", "edit"))
async def update_exercise(
    exercise_id: PathKey, body: ExerciseInput, content: AdminContentServiceDep, caller: CurrentUser
) -> AdminExercise:
    """A published exercise must stay complete (422 with the fields)."""
    return await content.update_exercise(caller, exercise_id, body)


@router.post("/exercises/{exercise_id}/publish", dependencies=admin_access("exercises", "publish"))
async def publish_exercise(
    exercise_id: PathKey, content: AdminContentServiceDep, caller: CurrentUser
) -> AdminExercise:
    """422 when incomplete; 409 `no_primary_muscle` without a primary muscle."""
    return await content.publish_exercise(caller, exercise_id)


@router.post("/exercises/{exercise_id}/unpublish", dependencies=admin_access("exercises", "publish"))
async def unpublish_exercise(
    exercise_id: PathKey, content: AdminContentServiceDep, caller: CurrentUser
) -> AdminExercise:
    """409 `featured` (live or scheduled) or `published_programs`."""
    return await content.unpublish_exercise(caller, exercise_id)


@router.delete("/exercises/{exercise_id}", status_code=204, dependencies=admin_access("exercises", "delete"))
async def delete_exercise(exercise_id: PathKey, content: AdminContentServiceDep, caller: CurrentUser) -> None:
    """409 `featured` or `in_use` (a program or someone's routine). Kept out of sight (archived) while in
    someone's history."""
    await content.delete_exercise(caller, exercise_id)


# --- muscles and groups ---


@router.get("/muscles", dependencies=admin_access("muscles", "view"))
async def list_muscles(content: AdminContentServiceDep, page: Page) -> CataloguePage[Muscle]:
    return await content.muscles(page)


@router.get("/muscles/summary", dependencies=admin_access("muscles", "view"))
async def muscle_summary(content: AdminContentServiceDep) -> dict[str, MuscleSummary]:
    """Per muscle: the exercises mapping it and its meshes in the live male model."""
    return await content.summary()


@router.get("/muscles/{muscle_id}", dependencies=admin_access("muscles", "view"))
async def get_muscle(muscle_id: PathKey, content: AdminContentServiceDep) -> Muscle:
    return await content.muscle(muscle_id)


@router.put("/muscles/{muscle_id}", dependencies=admin_access("muscles", "edit"))
async def update_muscle(
    muscle_id: PathKey, body: MuscleInput, content: AdminContentServiceDep, caller: CurrentUser
) -> Muscle:
    return await content.update_muscle(caller, muscle_id, body)


@router.get("/muscle-groups", dependencies=admin_access("muscles", "view"))
async def list_groups(content: AdminContentServiceDep) -> list[AdminMuscleGroup]:
    return await content.groups()


@router.post("/muscle-groups", status_code=201, dependencies=admin_access("muscles", "create"))
async def create_group(
    body: NewGroup, content: AdminContentServiceDep, caller: CurrentUser
) -> AdminMuscleGroup:
    return await content.create_group(caller, body)


@router.patch("/muscle-groups/{group_id}", dependencies=admin_access("muscles", "edit"))
async def rename_group(
    group_id: PathKey, body: GroupName, content: AdminContentServiceDep, caller: CurrentUser
) -> AdminMuscleGroup:
    return await content.rename_group(caller, group_id, body)


@router.delete("/muscle-groups/{group_id}", status_code=204, dependencies=admin_access("muscles", "delete"))
async def delete_group(group_id: PathKey, content: AdminContentServiceDep, caller: CurrentUser) -> None:
    """Groups made in the admin, while empty (409 `builtin_group` / `group_not_empty`)."""
    await content.delete_group(caller, group_id)
