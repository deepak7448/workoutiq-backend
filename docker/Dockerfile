# Build from the backend root, with the seed data (fitzone-design/data at the commit in fitzone-design.ref) as
# the `seed` build context:
#   docker buildx build -f docker/Dockerfile --build-context seed=../fitzone-design/data --target api .
#   docker buildx build -f docker/Dockerfile --build-context seed=../fitzone-design/data --target worker .
# api: the API (and the migration task); worker: the arq workers and the video encoder (the API image plus
# ffmpeg); backup: the weekly database dump (`--target backup`, needs no seed context).
#
# Every outside image is pinned by digest (docs/DEPLOY.md "Pins"): CI's `scripts/check_pins.py` fails while one
# isn't. Get a digest with `docker buildx imagetools inspect <image:tag>` and write `<image:tag>@sha256:<digest>`;
# Dependabot keeps them current after that.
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
# scripts/db_roles.py: the migration task grants the app role its rights after each upgrade.
COPY scripts ./scripts

# The RDS certificate authorities for Mumbai: every database connection checks the server's certificate and
# name against them (sslmode / ssl=verify-full; libpq and asyncpg both read PGSSLROOTCERT). Pin the file with
# `ADD --checksum=sha256:<sha256 of the file> --chmod=644 …` (docs/DEPLOY.md "Pins"); AWS publishes a new bundle when it
# rotates its CAs.
FROM scratch AS rds-ca
ADD --chmod=644 https://truststore.pki.rds.amazonaws.com/ap-south-1/ap-south-1-bundle.pem /rds-ca.pem

FROM python:3.12-slim AS runtime
# libmagic for python-magic (the upload pipeline sniffs file types from their bytes).
RUN apt-get update && apt-get install -y --no-install-recommends libmagic1 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --uid 10001 --no-create-home app
COPY --from=rds-ca /rds-ca.pem /etc/ssl/rds-ca.pem
ENV PGSSLROOTCERT=/etc/ssl/rds-ca.pem
WORKDIR /srv
COPY --from=build /srv /srv
# The app reads its rules (roles, progress, coach, notification defaults) from the seed files at startup.
COPY --from=seed . /srv/seed-data
ENV SEED_DATA_DIR=/srv/seed-data
ENV PATH="/srv/.venv/bin:$PATH" PYTHONUNBUFFERED=1

# The workers: one container per settings class (ARCHITECTURE §10). The same image runs the video encoder
# (`uvicorn app.encoder:app --port 8080`, its own container with no network and no secrets): ffmpeg and
# ffprobe check and re-encode admin videos (ARCHITECTURE §11a), prlimit (util-linux) caps them.
FROM runtime AS worker
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
# The encoder's root file system is read-only; ECS mounts a scratch volume on /tmp. Declaring it here makes
# Fargate give that volume the image's /tmp permissions (1777), so uid 10001 can write its temp files.
VOLUME ["/tmp"]
USER app
CMD ["arq", "app.worker.main.WorkerSettings"]

# The weekly pg_dump (scripts/backup.sh): pg_dump 16 to match the server, and the AWS CLI to stream the dump
# to the backups bucket. Built from the official Postgres image, not the app's.
FROM postgres:16-alpine AS backup
RUN apk add --no-cache aws-cli
COPY --from=rds-ca /rds-ca.pem /etc/ssl/rds-ca.pem
ENV PGSSLROOTCERT=/etc/ssl/rds-ca.pem
COPY scripts/backup.sh /usr/local/bin/backup.sh
USER postgres
CMD ["backup.sh"]

# Last, so a plain `docker build` makes the API.
FROM runtime AS api
USER app
EXPOSE 8000
# --no-access-log: our access_log middleware writes the one (redacted) line per request. Uvicorn reads
# FORWARDED_ALLOW_IPS from the environment: set it to the load balancer only, so X-Forwarded-For is trusted
# from nothing else (ARCHITECTURE §9).
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--no-access-log"]
