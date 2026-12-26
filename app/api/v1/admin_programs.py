"""The admin's Programs screen (API.md §19 `programs.*`)."""

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import AdminContentServiceDep, CurrentUser, PathKey, admin_access
from app.core.pagination import AdminPage
from app.schemas.admin_content import AdminProgram, ProgramInput, ProgramList, ProgramsSummary

router = APIRouter(prefix="/api/v1/admin/programs", tags=["admin"])


@router.get("", dependencies=admin_access("programs", "view"))
async def list_programs(
    content: AdminContentServiceDep, query: Annotated[ProgramList, Query()]
) -> AdminPage[AdminProgram]:
    """By name unless sorted."""
    return await content.programs(query)


@router.get("/summary", dependencies=admin_access("programs", "view"))  # before `/{program_id}`
async def programs_summary(content: AdminContentServiceDep) -> ProgramsSummary:
    return await content.programs_summary()


@router.get("/{program_id}", dependencies=admin_access("programs", "view"))
async def get_program(program_id: PathKey, content: AdminContentServiceDep) -> AdminProgram:
    return await content.program(program_id)


@router.post("", status_code=201, dependencies=admin_access("programs", "create"))
async def create_program(
    body: ProgramInput, content: AdminContentServiceDep, caller: CurrentUser
) -> AdminProgram:
    """A draft; routine minutes are estimated (40 s a set plus rest)."""
    return await content.create_program(caller, body)


@router.put("/{program_id}", dependencies=admin_access("programs", "edit"))
async def update_program(
    program_id: PathKey, body: ProgramInput, content: AdminContentServiceDep, caller: CurrentUser
) -> AdminProgram:
    return await content.update_program(caller, program_id, body)


@router.post("/{program_id}/publish", dependencies=admin_access("programs", "publish"))
async def publish_program(
    program_id: PathKey, content: AdminContentServiceDep, caller: CurrentUser
) -> AdminProgram:
    """409 `draft_exercise` while any exercise in it is a draft."""
    return await content.publish_program(caller, program_id)


@router.post("/{program_id}/unpublish", dependencies=admin_access("programs", "publish"))
async def unpublish_program(
    program_id: PathKey, content: AdminContentServiceDep, caller: CurrentUser
) -> AdminProgram:
    """409 `featured` while a live or scheduled slot shows it."""
    return await content.unpublish_program(caller, program_id)


@router.delete("/{program_id}", status_code=204, dependencies=admin_access("programs", "delete"))
async def delete_program(program_id: PathKey, content: AdminContentServiceDep, caller: CurrentUser) -> None:
    """409 `featured`. Kept out of sight (archived) while it is someone's active program."""
    await content.delete_program(caller, program_id)
