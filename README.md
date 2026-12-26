# workoutiq-backend

The server for workoutIQ (FITZONE): accounts, catalogue, workout sync from the phone, AI coach, subscriptions,
the admin API, and data export / deletion.

**Status (2026-12-27):** phases 0–11 are built and reviewed. The live server runs on **FastAPI Cloud** with
**Supabase** (PostgreSQL + S3 storage) and **Redis Cloud** at `https://workoutiq-backend.fastapicloud.dev`
(hosting decision 2026-12-18, DECISIONS D-1). The newest migration is `0007`. The AWS path in
[docs/DEPLOY.md](docs/DEPLOY.md) is kept for later.

## Set up on a new machine (step by step)

### 1. Install the tools (once)

| Tool | Version | Check |
|---|---|---|
| Python | 3.12 (not 3.13) | `python3.12 --version` |
| [uv](https://docs.astral.sh/uv/) | latest | `uv --version` |
| PostgreSQL | 16 | `psql --version` |
| Redis | 7 | `redis-cli ping` → `PONG` |
| MinIO (only for photo uploads locally) | RELEASE.2025-09-07 | `minio --version` |

Postgres and Redis run natively, not in Docker (DECISIONS D-12), so `make up` / `make down` only print a note.

### 2. Make the databases (once)

This needs a Postgres superuser. `workoutiq` is the app's database, and `workoutiq_test` is used by the tests.

```bash
sudo -u postgres psql -c "CREATE ROLE workoutiq LOGIN PASSWORD 'workoutiq' CREATEDB;" \
  -c "CREATE DATABASE workoutiq OWNER workoutiq;" -c "CREATE DATABASE workoutiq_test OWNER workoutiq;"
```

### 3. Install and configure

```bash
cd workoutiq-backend
uv sync                 # makes .venv from uv.lock
cp .env.example .env    # local placeholders only; .env is never committed or shared
```

`app/core/config.py` reads this one `.env` from any folder, and environment variables override it. Redis
DB 1 is the app and DB 9 is the catalogue cache. Leave `EMAIL_BACKEND=console` for local work: sign-up
codes are printed by the worker.

> **Careful:** if your `.env` points at the live database (`ENV=prod`), every `make` command below works on
> live data. For local work keep `ENV=dev` and the local `DATABASE_URL`, or override them per command.

### 4. Make the tables and load the catalogue

```bash
make migrate-local      # alembic upgrade head on the LOCAL database (to 0007), even if .env points at live
                        # another local database: make migrate-local LOCAL_DATABASE_URL=postgresql+asyncpg://…/workoutiq_local
                        # (make migrate uses whatever DATABASE_URL .env has)
make seed               # loads seed_data/ (muscles, exercises, foods, programs…); safe to re-run
uv run python -m scripts.create_staff --email you@example.com --role admin   # the first admin; asks for a password
```

Roles are `admin`, `content_editor` and `support`.

### 5. Run it

**Option A — everything in one terminal** (what the phone app needs: API on port 8010, worker, email worker
and MinIO). Ctrl+C stops all of it.

```bash
make local              # prints READY, then your 6-digit sign-up codes; logs go to build/local.log
```

**Option B — separate terminals:**

```bash
make dev                # API on http://localhost:8000 (health: /readyz, docs: /docs)
make worker             # second terminal: background jobs and email (dev prints the codes here)
```

To point the admin at this local API, set `WORKOUTIQ_API_URL` in `workoutiq-admin/.env.local`, and set
`ADMIN_ORIGIN=http://localhost:3000` in `.env`.

### 6. Check it works

```bash
curl -s http://localhost:8000/readyz      # {"status":"ok","db":"ok","redis":"ok","migrations":"ok"}
make check                                # ruff + mypy + pytest
```

The tests never read `.env`. They use `workoutiq_test` and Redis DBs 2 and 10 by default. Override them with
`TEST_DATABASE_URL`, `TEST_REDIS_URL` and `TEST_CACHE_REDIS_URL` (see `tests/settings.py`).

## Day-to-day steps

| When you… | Run |
|---|---|
| change a model | `make revision m="what changed"`, check the new file in `alembic/versions/`, then `make migrate-local`. Never edit an old migration |
| change `fitzone-design/data/*.json` | `make seed-sync` (copies it into `seed_data/`), then `make seed` |
| change a route or schema | `make openapi` (rewrites `docs/openapi.json`; CI checks it) |
| edit `app/core/messages.py` | `make messages` (rewrites `docs/messages.md`) |
| edit `app/templates/email/` | `make email-previews` (rewrites `docs/email-previews/*.html`) |
| add a product setting | a `ConfigKey` member plus a migration ([docs/CONFIGURATION.md](docs/CONFIGURATION.md)) |
| format and fix lint | `make fmt` |

### Real emails locally

To see real emails instead of the console print, run a local SMTP server and point the worker at it:

```bash
uv run python -m aiosmtpd -n -l localhost:1025    # prints every email it receives
EMAIL_BACKEND=smtp SMTP_HOST=localhost SMTP_PORT=1025 SMTP_SECURITY=none \
  SMTP_FROM="workoutIQ <no-reply@example.com>" make worker
```

### Photo storage (MinIO, local only)

Progress photos and avatars go to an S3 bucket through presigned links (ARCHITECTURE §11). Locally that is the
native MinIO binary. Set the `S3_*` lines in `.env` (pick your own local user and password), then:

```bash
make minio              # MinIO on 127.0.0.1:9000 (console :9001), data in .minio-data/
make bucket             # once: makes S3_PRIVATE_BUCKET
TEST_S3_ENDPOINT_URL=http://127.0.0.1:9000 uv run pytest tests/integration/test_storage_s3.py   # live check
```

Uploaded files are checked by the shared pipeline (ARCHITECTURE §11a). It reads the real type from the bytes,
refuses hidden content, decodes safely, and re-encodes to WebP with no metadata. There is no antivirus engine
(D-14).

## Deploy to the live server (FastAPI Cloud)

Do these in this order. The server goes first, so that the apps never call an endpoint that isn't live yet.

1. **Check locally:** `make check` passes and `make openapi` shows no unexpected change.
2. **Deploy the code:**
   ```bash
   uv run fastapi login     # once per machine
   uv run fastapi deploy    # uploads the app (.fastapicloudignore leaves out tests, docs, infra…)
   ```
3. **Run new migrations on live** (only if the release adds one). Use the live `DATABASE_URL`, which is the
   Supabase session pooler URL kept outside git:
   ```bash
   uv run alembic current           # see where live is
   uv run alembic upgrade head      # move it to the newest migration
   ```
4. **Reload the catalogue** (only if `seed_data/` changed): `make seed` against the live database.
5. **Check:** `curl -s https://workoutiq-backend.fastapicloud.dev/readyz`, then sign in to the admin.
6. **Then release the apps:** deploy the admin, and ship the phone build.

**Live settings** are set in the FastAPI Cloud dashboard as environment variables, never in a file in git. They
include `ENV=prod`, `DATABASE_URL`, `REDIS_URL`, `CACHE_REDIS_URL`, `JWT_KEYS`, `OTP_PEPPER`, `LOG_HASH_SALT`,
`ADMIN_ORIGIN`, the SMTP and `S3_*` settings, `JOBS_MODE=inline` and `CRON_SECRET`. Prod refuses to start
with placeholder values.

**Timed jobs:** FastAPI Cloud runs no worker process, so with `JOBS_MODE=inline` an outside scheduler
(cron-job.org) calls `POST /api/v1/internal/cron/{job}` with the `X-Cron-Secret` header:
`reconcile_subscriptions` hourly at :17, and `purge_expired` nightly at 21:41 UTC (ARCHITECTURE §10.2).

**Roll back:** redeploy the previous code with `fastapi deploy`. Migrations only move forward on live. If one
must be undone, write a new migration rather than running `alembic downgrade` on live data.

## Checks beyond `make check`

```bash
# Load test (dev or staging only): 200 phones syncing a 40-set workout and reading the catalogue.
uv run python -m scripts.loadtest_users 200 build/loadtest_tokens.json   # tokens to the file only, never printed
uv run locust -f loadtest/locustfile.py --headless --host http://localhost:8000 --users 200 --spawn-rate 20 --run-time 2m
# Fuzz every endpoint from the OpenAPI schema (dev server; a dev token).
uv run schemathesis run http://localhost:8000/openapi.json --checks all -H "Authorization: Bearer <token>"
# Backup and the restore drill (docs/runbooks/restore.md).
scripts/backup.sh build/drill.dump
LIVE_DATABASE_URL=… RESTORED_DATABASE_URL=… scripts/restore_drill.sh build/drill.dump
```

The role-split test (`tests/integration/test_db_roles.py`) needs a test database login that may create roles
(CI's can); it is skipped otherwise.

## Deploy on AWS (later option)

`infra/` (OpenTofu/Terraform: `global`, `modules/workoutiq`, `envs/staging`, `envs/prod`), `infra/deploy.sh`,
`.github/workflows/ci.yml` and `deploy.yml`, `docker/Dockerfile` (targets `api`, `worker`, `backup`; the seed data
is the `seed` build context). The first deploy, step by step: [docs/DEPLOY.md](docs/DEPLOY.md). Runbooks:
[restore](docs/runbooks/restore.md), [breach](docs/runbooks/breach.md) (draft). Security walk-through:
[docs/SECURITY.md](docs/SECURITY.md).

## Stack (fixed by the master spec §2)

Python 3.12 · FastAPI · Pydantic v2 · SQLAlchemy 2 (async) · Alembic · PostgreSQL 16 · Redis 7 · arq (background
jobs) · JWT access + refresh tokens with rotation · Argon2id · S3-compatible storage (local store: DECISIONS D-12) · Docker ·
pytest · uv · ruff · mypy. No Firebase as the backend. Secrets come from env vars only; `.env.example` is the only
env file in git.

## Docs

| File | What it covers |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | System design: diagrams, code layout, request flow, auth and roles, offline sync and idempotency, rate limits, jobs, files, AI coach, logs and metrics, errors, security, privacy (DPDP), performance, environments |
| [docs/DATA_MODEL.md](docs/DATA_MODEL.md) | Every table with columns, keys, indexes and constraints; ER diagram; delete and retention rules; which tables the seed loads from `fitzone-design/data/*.json` |
| [docs/API.md](docs/API.md) | Every endpoint under `/api/v1`, with auth, request/response, errors, idempotency, pagination; the Flutter sync contract rows; the admin API mapped to the admin's `AdminApi` |
| [docs/BUILD_PLAN.md](docs/BUILD_PLAN.md) | Phase 0 (local setup with exact commands and file contents) and phases 1–11, each with setup, files, endpoints, tables, tests, done checks, what it unlocks in the apps, and time; deployment, CI, backups, environments |
| [docs/DECISIONS.md](docs/DECISIONS.md) | Questions for you, each with options and a recommendation |
| [docs/DEPLOY.md](docs/DEPLOY.md) | The first deploy to AWS (staging, then production), day-to-day deploys, roll-backs, logs, backups, alarms |
| [docs/SECURITY.md](docs/SECURITY.md) | OWASP API Top 10 walk-through with the test behind each item |
| [docs/openapi.json](docs/openapi.json) | The API description (`make openapi`; served only in dev) |

## Sources

`../FITZONE_Complete_Master_Prompt.md` (§2, §14, §21–23, §25–28, §30–31) ·
`../WorkoutIQ_Physical_Activity_Specification.md` (§6, §7, §10) · `../automatic_gym_tracking_flutter_fastapi.md`
(§8, §10–12) · `../fitzone-design/PLAN.md` (milestone 6 "Backend contract") ·
`../workoutiq-mobile/lib/app/data/services/sync_api.dart`, `sync_service.dart` · `../fitzone-design/data/*.json` ·
`../workoutiq-admin/src/shared/lib/api/types.ts` · `../pending.md`.

