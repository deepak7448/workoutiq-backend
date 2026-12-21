from fastapi import APIRouter, Depends

from app.api.deps import (
    IMAGE_BODY,
    CurrentUser,
    FileBody,
    UploadsServiceDep,
    UsersServiceDep,
    current_user,
    rate_limit,
    sync_limit,
)
from app.schemas.me import (
    ActiveProgram,
    Consent,
    ConsentCreate,
    ConsentList,
    Goals,
    Me,
    Profile,
    ProfileUpdate,
    Settings,
    SettingsUpdate,
)
from app.schemas.uploads import MAX_PHOTO_BYTES, Upload, UploadRequest

# "Other reads: 300 / min per user" (ARCHITECTURE §9). current_user runs first, so the limit is per user.
router = APIRouter(
    prefix="/api/v1/me", tags=["me"], dependencies=[Depends(current_user), Depends(rate_limit("me", 300, 60))]
)


@router.get("")
async def get_me(caller: CurrentUser, users: UsersServiceDep) -> Me:
    return await users.me(caller.user.id)


@router.patch("/profile")
async def update_profile(body: ProfileUpdate, caller: CurrentUser, users: UsersServiceDep) -> Profile:
    return await users.update_profile(caller.user.id, body)


@router.put("/settings")
async def update_settings(body: SettingsUpdate, caller: CurrentUser, users: UsersServiceDep) -> Settings:
    return await users.update_settings(caller.user.id, body)


@router.get("/consents")
async def list_consents(caller: CurrentUser, users: UsersServiceDep) -> ConsentList:
    return await users.list_consents(caller.user.id)


@router.post("/consents", status_code=201)
async def add_consent(body: ConsentCreate, caller: CurrentUser, users: UsersServiceDep) -> Consent:
    return await users.add_consent(caller.user.id, body)


@router.put("/goals", dependencies=[sync_limit])
async def set_goals(body: Goals, caller: CurrentUser, users: UsersServiceDep) -> Goals:
    """The onboarding answers; `equipment_ids` must be catalogue equipment."""
    return await users.set_goals(caller.user.id, body)


@router.put("/active-program", dependencies=[sync_limit])
async def set_active_program(
    body: ActiveProgram, caller: CurrentUser, users: UsersServiceDep
) -> ActiveProgram:
    """A premium program on the free plan → 403 `premium_required`, while plan limits are on."""
    return await users.set_active_program(caller.user, body)


@router.put("/avatar", max_body_size=MAX_PHOTO_BYTES, openapi_extra=IMAGE_BODY, dependencies=[sync_limit])
async def put_avatar(body: FileBody, caller: CurrentUser, uploads: UploadsServiceDep) -> Upload:
    """The image file is the body. Checked before the answer: `ready`, or 422 with why it is refused."""
    return await uploads.put_avatar(caller.user.id, body)


@router.post("/avatar/uploads", status_code=201, dependencies=[sync_limit])
async def start_avatar_upload(body: UploadRequest, caller: CurrentUser, uploads: UploadsServiceDep) -> Upload:
    """For installed apps (new ones send the file with PUT above): PUT it to `upload_url` with
    `upload_headers`, then `POST /v1/uploads/{id}/complete`."""
    return await uploads.start_avatar(caller.user.id, body)


@router.delete("/avatar", status_code=204, dependencies=[sync_limit])
async def delete_avatar(caller: CurrentUser, users: UsersServiceDep) -> None:
    """The stored file too, and an upload still running: it can't set the photo afterwards."""
    await users.delete_avatar(caller.user.id)
