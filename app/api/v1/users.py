from fastapi import APIRouter, Depends

from app.api.deps import CurrentUser, UsersServiceDep, current_user, rate_limit
from app.schemas.me import (
    Consent,
    ConsentCreate,
    ConsentList,
    Me,
    Profile,
    ProfileUpdate,
    Settings,
    SettingsUpdate,
)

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
