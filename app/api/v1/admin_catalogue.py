"""The admin's Exercises and Muscles screens (API.md §19 `exercises.*`, `muscles.*`)."""

from collections.abc import Iterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request
from fastapi.responses import Response, StreamingResponse

from app.api.deps import (
    AdminContentServiceDep,
    CurrentUser,
    ExerciseCsvServiceDep,
    FileBody,
    PathKey,
    admin_access,
    rate_limit,
)
from app.core.errors import AppError
from app.core.messages import ErrorCode
from app.core.pagination import AdminPage
from app.core.permissions import can
from app.schemas.admin_content import (
    AdminExercise,
    AdminMuscle,
    AdminMuscleGroup,
    BulkRequest,
    BulkResult,
    ExerciseFilters,
    ExerciseInput,
    ExerciseList,
    ExercisesSummary,
    ExerciseUsage,
    GroupName,
    ImportCounts,
    ImportPreview,
    MuscleInput,
    MuscleList,
    MuscleSummary,
    NewGroup,
)
from app.services.admin.exercise_csv import MAX_FILE_BYTES, template_csv

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])

# Import previews read and check a whole file: 20 an hour per staff member (ARCHITECTURE §9 admin uploads).
IMPORTS_PER_HOUR = 20
CSV_BODY: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {"text/csv": {"schema": {"type": "string", "format": "binary"}}},
    }
}
# The token `POST /exercises/import` gives (secrets.token_urlsafe(24)).
ImportToken = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{32}$")]


def require(request: Request, caller: CurrentUser, action: str) -> None:
    """A second permission a route needs beyond the one it declares."""
    if not can(request.app.state.rbac, caller.role, "exercises", action):
        raise AppError(ErrorCode.FORBIDDEN)


# --- exercises ---


@router.get("/exercises", dependencies=admin_access("exercises", "view"))
async def list_exercises(
    content: AdminContentServiceDep, query: Annotated[ExerciseList, Query()]
) -> AdminPage[AdminExercise]:
    """Drafts and published, by name unless sorted. `muscle`: those mapping it in either role."""
    return await content.exercises(query)


# Before `/exercises/{exercise_id}`, which would take these words as an id.
@router.get("/exercises/summary", dependencies=admin_access("exercises", "view"))
async def exercises_summary(content: AdminContentServiceDep) -> ExercisesSummary:
    """Counts for the list's stat tiles: every live exercise, published, draft, and those with no media."""
    return await content.exercises_summary()


@router.get(
    "/exercises/export.csv",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/csv": {}}}},
    dependencies=admin_access("exercises", "view"),
)
async def export_exercises(
    csv: ExerciseCsvServiceDep, filters: Annotated[ExerciseFilters, Query()]
) -> StreamingResponse:
    """The list's rows (same filters and order) as CSV; 422 `rows` `too_large` over the row limit."""
    lines: Iterator[str] = await csv.export(filters)
    headers = {"Content-Disposition": 'attachment; filename="exercises.csv"'}
    return StreamingResponse(lines, media_type="text/csv; charset=utf-8", headers=headers)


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


@router.post("/exercises/bulk", dependencies=admin_access("exercises", "publish"))
async def bulk_exercises(
    body: BulkRequest, content: AdminContentServiceDep, caller: CurrentUser, request: Request
) -> BulkResult:
    """The single publish / unpublish / delete for each id, with its rules; each done or blocked on its
    own. `delete` also needs `exercises.delete`."""
    if body.action == "delete":
        require(request, caller, "delete")
    return await content.bulk(caller, body)


@router.get(
    "/exercises/import/template.csv",
    status_code=200,
    response_class=Response,
    responses={200: {"content": {"text/csv": {}}}},
    dependencies=admin_access("exercises", "create"),
)
async def import_template() -> Response:
    """The export's header and one example new row (empty id) that imports as a create."""
    headers = {
        "Content-Disposition": 'attachment; filename="exercises-template.csv"',
        "Cache-Control": "no-store",
    }
    return Response(template_csv(), media_type="text/csv; charset=utf-8", headers=headers)


@router.post(
    "/exercises/import",
    max_body_size=MAX_FILE_BYTES,
    openapi_extra=CSV_BODY,
    dependencies=[
        *admin_access("exercises", "create"),
        Depends(rate_limit("admin_imports", IMPORTS_PER_HOUR, 3600)),
    ],
)
async def preview_import(
    body: FileBody, csv: ExerciseCsvServiceDep, caller: CurrentUser, request: Request
) -> ImportPreview:
    """The CSV file as the body. Saves nothing: per row what applying would do. Also needs
    `exercises.edit`."""
    require(request, caller, "edit")
    return await csv.preview(caller, body)


@router.post("/exercises/import/{token}/apply", dependencies=admin_access("exercises", "create"))
async def apply_import(
    token: ImportToken, csv: ExerciseCsvServiceDep, caller: CurrentUser, request: Request
) -> ImportCounts:
    """The preview's changes, all or none: 409 `import_outdated` when anything changed since it."""
    require(request, caller, "edit")
    return await csv.apply(caller, token)


# --- muscles and groups ---


@router.get("/muscles", dependencies=admin_access("muscles", "view"))
async def list_muscles(
    content: AdminContentServiceDep, query: Annotated[MuscleList, Query()]
) -> AdminPage[AdminMuscle]:
    return await content.muscles(query)


@router.get("/muscles/summary", dependencies=admin_access("muscles", "view"))
async def muscle_summary(content: AdminContentServiceDep) -> dict[str, MuscleSummary]:
    """Per muscle: how many exercises map it."""
    return await content.summary()


@router.get("/muscles/{muscle_id}", dependencies=admin_access("muscles", "view"))
async def get_muscle(muscle_id: PathKey, content: AdminContentServiceDep) -> AdminMuscle:
    return await content.muscle(muscle_id)


@router.put("/muscles/{muscle_id}", dependencies=admin_access("muscles", "edit"))
async def update_muscle(
    muscle_id: PathKey, body: MuscleInput, content: AdminContentServiceDep, caller: CurrentUser
) -> AdminMuscle:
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
