.PHONY: up down dev worker migrate seed revision lint fmt type test check messages email-previews openapi

# Postgres and Redis run natively on this machine for now (user decision 2026-12-10);
# docker/docker-compose.yml is kept for later.
up down:
	@echo "services run natively for now (user decision 2026-12-10); see README"

dev:
	uv run uvicorn app.main:create_app --factory --reload --port 8000 --no-access-log

# Sends queued email (dev: prints it, codes included, to this terminal).
worker:
	uv run arq app.worker.main.WorkerSettings & uv run arq app.worker.main.EmailWorkerSettings; wait

migrate:
	uv run alembic upgrade head

# Loads fitzone-design/data in place; safe to re-run. `make seed args=--check` only checks the files.
seed:
	uv run python -m app.seed $(args)

revision:
	uv run alembic revision --autogenerate -m "$(m)"

lint:
	uv run ruff check . && uv run ruff format --check .

fmt:
	uv run ruff format . && uv run ruff check --fix .

type:
	uv run mypy app tests

test:
	uv run pytest --cov=app

check: lint type test

messages:
	uv run python -m scripts.messages_doc

email-previews:
	uv run python -m scripts.email_previews

openapi:
	uv run python -c "import json; from app.main import create_app; print(json.dumps(create_app().openapi(), indent=2))" > docs/openapi.json
