# Build from the backend root: `docker build -f docker/Dockerfile .` (the API, the default target) and
# `docker build -f docker/Dockerfile --target worker .` (the arq workers: the API image plus ffmpeg).
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv
WORKDIR /srv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
# Dependencies first so code changes don't invalidate the cached layer.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project
COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app

FROM python:3.12-slim AS runtime
# libmagic for python-magic (the upload pipeline sniffs file types from their bytes).
RUN apt-get update && apt-get install -y --no-install-recommends libmagic1 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --uid 10001 --no-create-home app
WORKDIR /srv
COPY --from=build /srv /srv
ENV PATH="/srv/.venv/bin:$PATH" PYTHONUNBUFFERED=1

# The workers: ffmpeg and ffprobe check and re-encode admin videos (ARCHITECTURE §11a); prlimit (util-linux)
# caps them. Run one container per settings class (ARCHITECTURE §10).
FROM runtime AS worker
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
USER app
CMD ["arq", "app.worker.main.WorkerSettings"]

FROM runtime AS api
USER app
EXPOSE 8000
# --no-access-log: our access_log middleware writes the one (redacted) line per request. Uvicorn reads
# FORWARDED_ALLOW_IPS from the environment: set it to the load balancer only, so X-Forwarded-For is trusted
# from nothing else (ARCHITECTURE §9).
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--no-access-log"]
