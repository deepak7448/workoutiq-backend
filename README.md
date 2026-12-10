# workoutiq-backend

The server for workoutIQ (FITZONE): accounts, catalogue, workout sync from the phone, AI coach, subscriptions,
the admin API, and data export / deletion.

**Status: Phase 1 (core and auth) built.** Register / verify (email code) / sign-in / refresh rotation / sign-out,
password reset and change, staff cookie sign-in with CSRF, RBAC from `admin_demo.json`, `/api/v1/me`, app config,
one error format, request ids, access logs without secrets, rate limits. Email goes out over SMTP
(provider still open, DECISIONS D-5); dev prints it to the console by default. The phone (`../workoutiq-mobile/`) still runs without a server (`NoServerSyncApi`) and the admin
(`../workoutiq-admin/`) on sample data.

## Run locally

Postgres 16 and Redis run natively on this machine for now (user decision 2026-12-10, DECISIONS D-12); Docker
is not used, so `make up` / `make down` only print a note. One-time database set-up (needs a Postgres superuser):

```bash
sudo -u postgres psql -c "CREATE ROLE workoutiq LOGIN PASSWORD 'workoutiq' CREATEDB;" \
  -c "CREATE DATABASE workoutiq OWNER workoutiq;" -c "CREATE DATABASE workoutiq_test OWNER workoutiq;"
```

Then:

```bash
uv sync                 # .venv from uv.lock
cp .env.example .env    # local placeholders only; .env is never shared
make migrate            # alembic upgrade head
make check              # ruff + mypy + pytest (tests use workoutiq_test and Redis DB 2)
make dev                # http://localhost:8000/readyz (API docs at /docs)
make worker             # in a second terminal: sends queued email; dev prints sign-up codes here
make messages           # after editing app/core/messages.py: rewrites docs/messages.md
make email-previews     # after editing app/templates/email/: rewrites docs/email-previews/*.html
uv run python -m scripts.create_staff --email you@example.com --role admin   # first admin; prompts for a password
```

To see real emails instead of the console print, run a local SMTP server and point the worker at it:

```bash
uv run python -m aiosmtpd -n -l localhost:1025    # prints every email it receives
EMAIL_BACKEND=smtp SMTP_HOST=localhost SMTP_PORT=1025 SMTP_SECURITY=none \
  SMTP_FROM="workoutIQ <no-reply@example.com>" make worker
```

### Photo storage (MinIO, local only)

Progress photos and avatars go to an S3 bucket through presigned links (ARCHITECTURE §11). Locally that is the
native MinIO binary (`/usr/local/bin/minio`, RELEASE.2025-09-07; DECISIONS D-12). Set the `S3_*` lines in `.env`
(placeholders in `.env.example`; pick your own local user and password), then:

```bash
make minio              # MinIO on 127.0.0.1:9000 (console :9001), data in .minio-data/
make bucket             # once: makes S3_PRIVATE_BUCKET
make worker             # the upload checks run in the worker (python-magic needs libmagic: apt's libmagic1)
TEST_S3_ENDPOINT_URL=http://127.0.0.1:9000 uv run pytest tests/integration/test_storage_s3.py   # live check
```

Uploaded files are checked in the worker by the shared pipeline (ARCHITECTURE §11a): real type from the bytes,
no hidden content, safe decode, re-encode to WebP with no metadata. There is no antivirus engine (D-14).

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

## Sources

`../FITZONE_Complete_Master_Prompt.md` (§2, §14, §21–23, §25–28, §30–31) ·
`../WorkoutIQ_Physical_Activity_Specification.md` (§6, §7, §10) · `../automatic_gym_tracking_flutter_fastapi.md`
(§8, §10–12) · `../fitzone-design/PLAN.md` (milestone 6 "Backend contract") ·
`../workoutiq-mobile/lib/app/data/services/sync_api.dart`, `sync_service.dart` · `../fitzone-design/data/*.json` ·
`../workoutiq-admin/src/shared/lib/api/types.ts` · `../pending.md`.

Note: AGENTS.md still names this folder `backend/`; it becomes `workoutiq-backend/` once the plan is approved.
