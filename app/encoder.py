"""The video encoder container (ARCHITECTURE §11a step 8; user decision 2026-12-11):
`uvicorn app.encoder:app --port 8080`. It runs `clean_video` (ffprobe + ffmpeg) on the bytes the video worker
sends and answers with the clean MP4. It reads no settings and holds no secret. In staging and prod only the
video worker's security group may reach it, and its subnets have no route to the internet: only the VPC
endpoints for its image and logs, and S3 through a gateway endpoint whose policy allows our own buckets (and
ECR's image layers) only. So an exploit in a decoder reaches no secret, no AWS role and no outside host."""

import asyncio

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from app.clients.video_encoder import CLEAN_PATH, DURATION, HEIGHT, WIDTH
from app.core.messages import ErrorCode
from app.core.streams import read_capped
from app.schemas.uploads import MB, VIDEO_MAX_MB, VIDEO_MAX_S
from app.services.file_checks import FileRefused
from app.services.video import STORED_TYPE, clean_video

# One request at a time, from reading its body to the answer: each encode takes two CPU threads and up to
# 1.5 GiB (services/video.py), and a second request is turned away (503) before its body is read, so no
# queue of 100 MB bodies can build up in memory. The worker tries again later.
one_at_a_time = asyncio.Lock()


def refused(reason: ErrorCode) -> JSONResponse:
    return JSONResponse({"reason": reason}, status_code=422)


async def clean(request: Request) -> Response:
    try:
        max_bytes = min(int(request.query_params["max_bytes"]), VIDEO_MAX_MB * MB)
        max_seconds = min(int(request.query_params["max_seconds"]), VIDEO_MAX_S)
    except (KeyError, ValueError):
        return JSONResponse({"reason": ErrorCode.BAD_REQUEST}, status_code=400)
    if one_at_a_time.locked():
        return JSONResponse({"reason": "busy"}, status_code=503)
    async with one_at_a_time:  # taken at once: nothing awaits between the check and here
        data = await read_capped(request.stream(), max_bytes)
        if data is None:
            return refused(ErrorCode.FILE_TOO_LARGE)
        try:
            video = await clean_video(data, max_bytes, max_seconds)
        except FileRefused as error:
            return refused(error.reason)
    headers = {WIDTH: str(video.width), HEIGHT: str(video.height), DURATION: str(video.duration_s)}
    return Response(video.data, media_type=STORED_TYPE, headers=headers)


async def healthz(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


app = Starlette(routes=[Route(CLEAN_PATH, clean, methods=["POST"]), Route("/healthz", healthz)])
