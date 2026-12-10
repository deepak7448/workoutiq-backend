from fastapi import APIRouter

from app.api.v1 import anatomy, auth, equipment, exercises, meta, muscles, nutrition, programs, users
from app.schemas.errors import ErrorResponse

# Each router carries its full "/api/v1/..." prefix, so scope["route"].path is the whole route template for
# the access log (FastAPI 0.166 keeps an include prefix out of the route's own path).
# ARCHITECTURE §17: 1 MB JSON bodies, else 413 `payload_too_large` (see middleware/body_limit.py). The sync
# batch (phase 3) needs 5 MB on its own route.
MAX_JSON_BODY_BYTES = 1_000_000

api_router = APIRouter(responses={"default": {"model": ErrorResponse}}, max_body_size=MAX_JSON_BODY_BYTES)
api_router.include_router(auth.router)
api_router.include_router(users.router)
api_router.include_router(meta.router)
api_router.include_router(muscles.router)
api_router.include_router(anatomy.router)
api_router.include_router(exercises.router)
api_router.include_router(equipment.router)
api_router.include_router(programs.router)
api_router.include_router(nutrition.router)
