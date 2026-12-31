.PHONY: up down dev local worker minio bucket migrate migrate-local seed seed-sync revision lint fmt type test check messages email-previews openapi upload-videos store-videos

# Postgres and Redis run natively on this machine for now (user decision 2026-12-10);
# docker/docker-compose.yml is kept for later.
up down:
	@echo "services run natively for now (user decision 2026-12-10); see README"

dev:
	uv run uvicorn app.main:create_app --factory --reload --port 8000 --no-access-log

# Everything the phone app needs, in one terminal (port 8010). Ctrl+C stops it.
local:
	@scripts/run_local.sh

# Sends queued email (dev: prints it, codes included, to this terminal).
worker:
	uv run arq app.worker.main.WorkerSettings & uv run arq app.worker.main.EmailWorkerSettings & uv run arq app.worker.main.VideoWorkerSettings; wait

# Local photo storage: the native MinIO binary (DECISIONS D-12), on localhost only. The user and password come
# from S3_ACCESS_KEY_ID / S3_SECRET_ACCESS_KEY in .env; data stays in MINIO_DATA.
MINIO_DATA ?= .minio-data
minio:
	set -a; . ./.env; set +a; MINIO_ROOT_USER=$$S3_ACCESS_KEY_ID MINIO_ROOT_PASSWORD=$$S3_SECRET_ACCESS_KEY \
	  minio server $(MINIO_DATA) --address 127.0.0.1:9000 --console-address 127.0.0.1:9001

# Once, with `make minio` running: makes S3_PRIVATE_BUCKET (private; no public policy).
bucket:
	uv run python -m scripts.create_bucket

migrate:
	uv run alembic upgrade head
# The same against the local database, whatever .env says (it may point at live). Override with
# `make migrate-local LOCAL_DATABASE_URL=...`.
LOCAL_DATABASE_URL ?= postgresql+asyncpg://workoutiq:workoutiq@localhost:5432/workoutiq
migrate-local:
	ENV=dev DATABASE_URL=$(LOCAL_DATABASE_URL) uv run alembic upgrade head

# Loads seed_data/ (a copy of fitzone-design/data); safe to re-run. `make seed args=--check` only checks the files.
seed:
	uv run python -m app.seed $(args)

# Copies fitzone-design/data into seed_data/ after a data change; `make seed-sync args=--check` only compares.
seed-sync:
	uv run python scripts/sync_seed.py $(args)

revision:
	uv run alembic revision --autogenerate -m "$(m)"

lint:
	uv run ruff check . && uv run ruff format --check .

fmt:
	uv run ruff format . && uv run ruff check --fix .

type:
	uv run mypy app tests scripts

test:
	uv run pytest --cov=app

check: lint type test

messages:
	uv run python -m scripts.messages_doc

email-previews:
	uv run python -m scripts.email_previews

# Uploads <exercise_id>.mp4 files through the admin media API; asks for a staff email and password.
# `make upload-videos server=http://localhost:8010 folder=path/to/videos`
upload-videos:
	uv run python -m scripts.upload_exercise_videos $(server) $(folder)

# For a server with no video encoder: checks our own videos here and stores them straight into the database and
# storage of the env file given (`make store-videos envfile=.env.prod email=you@example.com folder=...`).
store-videos:
	set -a; . ./$(envfile); set +a; uv run python -m scripts.store_exercise_videos --email $(email) $(folder)

openapi:
	uv run python -c "import json; from app.main import create_app; print(json.dumps(create_app().openapi(), indent=2))" > docs/openapi.json
