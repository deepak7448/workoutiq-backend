from fastapi import APIRouter

from app.api.v1 import (
    activity,
    admin_config,
    ai_coach,
    anatomy,
    auth,
    equipment,
    exercises,
    heart_rate,
    imports,
    measurements,
    meta,
    muscles,
    notifications,
    nutrition,
    privacy,
    programs,
    progress,
    recovery,
    subscriptions,
    users,
    workouts,
)
from app.schemas.errors import ErrorResponse

# Each router carries its full "/api/v1/..." prefix, so scope["route"].path is the whole route template for
# the access log (FastAPI 0.166 keeps an include prefix out of the route's own path).
# ARCHITECTURE §17: 1 MB JSON bodies, else 413 `payload_too_large` (see middleware/body_limit.py). The sync
# workout routes allow 5 MB (workouts.SYNC_MAX_BODY_BYTES).
MAX_JSON_BODY_BYTES = 1_000_000

api_router = APIRouter(responses={"default": {"model": ErrorResponse}}, max_body_size=MAX_JSON_BODY_BYTES)
api_router.include_router(auth.router)
api_router.include_router(users.router)
api_router.include_router(meta.router)
api_router.include_router(admin_config.router)
api_router.include_router(muscles.router)
api_router.include_router(anatomy.router)
api_router.include_router(exercises.router)
api_router.include_router(equipment.router)
api_router.include_router(programs.router)
api_router.include_router(programs.me_router)
api_router.include_router(nutrition.router)
api_router.include_router(nutrition.log_router)
api_router.include_router(workouts.router)
api_router.include_router(privacy.router)
api_router.include_router(heart_rate.router)
api_router.include_router(imports.router)
api_router.include_router(activity.router)
api_router.include_router(measurements.router)
api_router.include_router(progress.router)
api_router.include_router(recovery.router)
api_router.include_router(ai_coach.router)
api_router.include_router(notifications.router)
api_router.include_router(subscriptions.router)
api_router.include_router(subscriptions.webhooks_router)
