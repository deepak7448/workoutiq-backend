# workoutIQ backend: build plan

Status: **plan, waiting for your approval.** Nothing below has been run. Date: 2026-12-10.

How to read this: Phase 0 sets up the machine. Phases 1–11 each add one working slice, with its own tables,
endpoints, tests and a "done" check you can run. Each phase ends green (lint, types, tests) before the next starts.
Times are for one developer working with Claude, like the estimates in `pending.md`.

Design: [ARCHITECTURE.md](ARCHITECTURE.md) · tables: [DATA_MODEL.md](DATA_MODEL.md) · endpoints: [API.md](API.md) ·
your decisions: [DECISIONS.md](DECISIONS.md).

---

## Overview

| Phase | Slice | Needs from you first | Time |
|---|---|---|---|
| 0 | Local dev setup | D-20 (where the code lives) | 0.5 day |
| 1 | Core + auth | D-5 email (dev uses a fake), D-6 | 2 days |
| 2 | Catalogue + seed | D-17 | 1.5 days |
| 3 | Workouts sync (Flutter contract) | approve `dio` in the phone app | 1.5 days |
| 4a | Imports + heart rate (**done 2026-12-10; security PASS; fix round 1**) | D-16 (decided) | 0.5–1 day |
| 4b | Activity (**DONE (security fix round 1) 2026-12-10**; D-8 option A, built before the phone's Activity tab) | D-8 (decided) | 1 day |
| 5 | Profile data: routines, favourites, nutrition, measurements, progress, recovery (**DONE** 2026-12-11: reviews + fix round 1, admin Config sections) | D-19 (decided) | 2 days |
| 6 | AI coach (**DONE** 2026-12-11: reviews + fix rounds 1–3, admin Coach limits; D-2 decided: Groq via LangChain; tested with FakeAI, the live answer waits for the user's key) | D-2 (decided) | 2 days |
| 7 | Notifications (**DONE** 2026-12-11: D-3 = A, preferences only; reviews + fix round 1) | D-3 (decided) | 0.5 day |
| 8 | Subscriptions (**DONE on fake stores** 2026-12-11: D-4 = A, Play + App Store; reviews + fix rounds 1–3, sandbox allow-list, purchases tied to accounts, admin "Test purchase accounts" card; **open:** one sandbox purchase + restore on each store, waits for the user's store accounts) | D-4 (decided), store accounts | 2–2.5 days |
| 9 | Admin API (**DONE, backend only** 2026-12-11: D-14 decided; reviews + fix rounds 1–2 (parts 1–2) and 1–2 (parts 3–4); migrations 0013–0016; `make check` 2050 passed; **open:** the admin suite in http mode, deferred by the user with the admin ↔ API integration, see pending.md) | D-14 (decided) | 3–4 days |
| 10 | Export, delete, DPDP (**DONE** 2026-12-12: D-9 and D-11 decided; reviews + fix rounds 1–2, security PASS; migrations 0017–0019; `make check` 2151 passed, 98%; **open for Phase 11:** DB role split for the audit log, bucket lifecycle rules, 1-year log archive, restore drill) | D-9, D-11 (decided) | 1–1.5 days |
| 11 | Hardening, deploy, CI/CD, backups (**DONE locally** 2026-12-12: D-1 AWS Mumbai one account locked down, D-13 Sentry, D-20 own repo; reviews + fix rounds 1–3, security PASS; `make check` 2250 passed, 98%; restore drill PASS; **open:** 17 version pins, then the first staging deploy on your AWS account, domain and GitHub repo, see docs/DEPLOY.md) | D-1, D-13, D-20 (decided) | 2–3 days |
| | **Total** | | **about 19–23 working days** |

Order notes:
- 1 → 2 → 3 is the critical path: the phone's sync engine is already built and waiting (PLAN.md milestone 6).
- 4b waits for pending.md items 1, 2 and 4 (Activity tab, background import) on the phone; building the server
  side first would mean guessing the payload.
- **Phase 10 is a launch gate:** no real person signs up on production before export and account deletion work
  (Play and App Store both require in-app account deletion for apps that create accounts).
- Phases 6, 7, 8 and 9 don't depend on each other; their order can follow your decisions.

---

## Phase 0 — Local dev setup (0.5 day)

**Status 2026-12-10: DONE.** Verified against native Postgres 16 + Redis: `make migrate` (0000), round-trip
downgrade/upgrade OK, `alembic check` "No new upgrade operations detected", `make check` lint + mypy + 10 passed
(93% coverage), `/readyz` `{"status":"ok","db":"ok","redis":"ok","migrations":"ok"}`. The `workoutiq` role was
created with the user's postgres login (not stored anywhere); the existing empty `workoutiq` DB was handed to it. Where the build differs from the drafts below:
- **No Docker for local dev (user decision, DECISIONS D-12 note):** native Postgres 5432 and Redis 6379 (DB 1 dev,
  DB 2 tests); `make up`/`down` only print a note. Compose and Dockerfile kept for later; compose has no MinIO
  (image gone from Docker Hub) and no `api`/`worker` services (phase 1 adds them with in-network URLs).
- **Extensions live in migration `0000_extensions`**, not in `initdb` (the native cluster has no initdb hook, and
  managed databases need them too); `initdb/01-init.sql` only creates `workoutiq_test`.
- `.env.example` lists only what Phase 0 reads (+ `POSTGRES_PASSWORD` for compose); each later phase adds its own.
- `types-redis` dropped (redis-py ships its own types and the stubs conflict). `make type` checks `app` and `tests`.
- `make dev` uses `uvicorn app.main:create_app --factory` so importing `app.main` has no side effects.
- `make worker`, `make seed*` come with the phases that add `app/worker` and `app/seed`. `pre-commit install`
  skipped (no git, D-20).
- Staging, like prod, refuses placeholder or <32-byte `JWT_KEYS` secrets.

**Goal.** An empty FastAPI app that starts, connects to Postgres, Redis and MinIO in Docker, passes lint, type check
and one test, with migrations ready.

### 0.1 Tools (already on this machine)
`docker` (with compose v2), `psql`, `uv`, Python 3.12 at `~/.local/bin/python3.12`. Nothing to install globally.

### 0.2 Create the project

```bash
cd /home/deepak/Desktop/projects/workout/workoutiq-backend
uv python pin 3.12                       # uses ~/.local/bin/python3.12 (uv finds it on PATH)
# pyproject.toml is written by hand (content below), then:
uv sync                                  # creates .venv and uv.lock
uv run alembic init -t async alembic     # async template; env.py then edited to read app settings
cp .env.example .env                     # local only; .env is git-ignored and blocked by the repo hook
uv run pre-commit install
```

### 0.3 `pyproject.toml` (content to create)

Versions are **minimums** from what I know today; `uv lock` pins the exact versions at setup and the lock file is
committed. I could not check for newer releases (no network in this task).

```toml
[project]
name = "workoutiq-backend"
version = "0.1.0"
requires-python = ">=3.12,<3.13"
dependencies = [
  "fastapi>=0.115",
  "uvicorn[standard]>=0.32",
  "pydantic>=2.10",
  "pydantic-settings>=2.7",
  "email-validator>=2.2",
  "sqlalchemy[asyncio]>=2.0.36",
  "asyncpg>=0.30",
  "alembic>=1.14",
  "redis>=5.2",
  "arq>=0.26",
  "argon2-cffi>=23.1",
  "pyjwt[crypto]>=2.10",
  "structlog>=24.4",
  "httpx>=0.28",              # outbound calls (stores, AI, Google certs)
  "aioboto3>=13.2",           # S3 / MinIO
  "python-multipart>=0.0.20",
  "prometheus-client>=0.21",
]

[project.optional-dependencies]
auth-social = ["google-auth>=2.36"]          # phase 1b

[dependency-groups]
dev = [
  "pytest>=8.3",
  "pytest-asyncio>=0.24",
  "pytest-cov>=6.0",
  "asgi-lifespan>=2.1",
  "time-machine>=2.16",
  "ruff>=0.8",
  "mypy>=1.13",
  "pre-commit>=4.0",
  "types-redis",
]

[tool.ruff]
line-length = 110
target-version = "py312"
[tool.ruff.lint]
select = ["E", "F", "I", "B", "UP", "S", "ASYNC", "RUF", "PT", "SIM"]
[tool.ruff.lint.per-file-ignores]
"tests/**" = ["S101"]

[tool.mypy]
python_version = "3.12"
strict = true
plugins = ["pydantic.mypy"]

[tool.pytest.ini_options]
asyncio_mode = "auto"
markers = ["unit", "integration", "contract"]
addopts = "-ra --strict-markers"
```

**Decided:** mypy (strict, with the Pydantic plugin) over pyright — it runs from `uv` with no Node.

### 0.4 `docker/docker-compose.yml` (content to create)

Host ports are moved off the defaults (5433, 6380) in case a local Postgres/Redis already runs.

```yaml
name: workoutiq
services:
  postgres:
    image: postgres:16-alpine
    environment:
      POSTGRES_USER: workoutiq
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?set in .env}
      POSTGRES_DB: workoutiq
    ports: ["127.0.0.1:5433:5432"]
    volumes:
      - pgdata:/var/lib/postgresql/data
      - ./initdb:/docker-entrypoint-initdb.d:ro     # creates workoutiq_test + extensions
    healthcheck: { test: ["CMD-SHELL", "pg_isready -U workoutiq"], interval: 5s, retries: 10 }

  redis:
    image: redis:7-alpine
    command: ["redis-server", "--appendonly", "no", "--save", ""]
    ports: ["127.0.0.1:6380:6379"]
    healthcheck: { test: ["CMD", "redis-cli", "ping"], interval: 5s, retries: 10 }

  minio:
    image: minio/minio:<pinned-tag>        # pin at setup; see D-12
    command: server /data --console-address ":9001"
    environment:
      MINIO_ROOT_USER: ${S3_ACCESS_KEY:?}
      MINIO_ROOT_PASSWORD: ${S3_SECRET_KEY:?}
    ports: ["127.0.0.1:9000:9000", "127.0.0.1:9001:9001"]
    volumes: [miniodata:/data]

  minio-init:
    image: minio/mc:<pinned-tag>
    depends_on: [minio]
    entrypoint: >
      sh -c "mc alias set local http://minio:9000 $${S3_ACCESS_KEY} $${S3_SECRET_KEY} &&
             mc mb -p local/wiq-public local/wiq-private &&
             mc anonymous set download local/wiq-public"
    environment: { S3_ACCESS_KEY: "${S3_ACCESS_KEY}", S3_SECRET_KEY: "${S3_SECRET_KEY}" }

  # api and worker are added in phase 1 (profile "app") so `make dev` can still run the API on the host
  api:
    profiles: ["app"]
    build: { context: .., dockerfile: docker/Dockerfile }
    env_file: ../.env
    ports: ["127.0.0.1:8000:8000"]
    volumes: ["../../fitzone-design/data:/seed:ro"]
    depends_on: { postgres: { condition: service_healthy }, redis: { condition: service_healthy } }
  worker:
    profiles: ["app"]
    build: { context: .., dockerfile: docker/Dockerfile }
    command: ["arq", "app.worker.main.WorkerSettings"]
    env_file: ../.env
    depends_on: [postgres, redis]

volumes: { pgdata: {}, miniodata: {} }
```

`docker/initdb/01-init.sql`:
```sql
CREATE DATABASE workoutiq_test OWNER workoutiq;
\c workoutiq
CREATE EXTENSION IF NOT EXISTS pgcrypto; CREATE EXTENSION IF NOT EXISTS citext;
CREATE EXTENSION IF NOT EXISTS pg_trgm;  CREATE EXTENSION IF NOT EXISTS btree_gist;
\c workoutiq_test
CREATE EXTENSION IF NOT EXISTS pgcrypto; CREATE EXTENSION IF NOT EXISTS citext;
CREATE EXTENSION IF NOT EXISTS pg_trgm;  CREATE EXTENSION IF NOT EXISTS btree_gist;
```
(Migrations also `CREATE EXTENSION IF NOT EXISTS`, so managed databases get them too.)

### 0.5 `.env.example` (content to create; placeholders only, never real values)

```bash
# --- app ---
ENV=dev                                   # dev | test | staging | prod
LOG_LEVEL=info
API_BASE_PATH=/api
ADMIN_ORIGIN=http://localhost:3000
LOG_HASH_SALT=change-me                   # salts user ids in logs

# --- database / cache ---
POSTGRES_PASSWORD=change-me
DATABASE_URL=postgresql+asyncpg://workoutiq:change-me@127.0.0.1:5433/workoutiq
TEST_DATABASE_URL=postgresql+asyncpg://workoutiq:change-me@127.0.0.1:5433/workoutiq_test
REDIS_URL=redis://127.0.0.1:6380/0
TEST_REDIS_URL=redis://127.0.0.1:6380/15

# --- auth ---
JWT_KEYS=[{"kid":"k1","secret":"change-me-32-bytes-minimum"}]
ACCESS_TOKEN_TTL_S=900
REFRESH_TOKEN_TTL_S=2592000
EMAIL_CODE_PEPPER=change-me

# --- object storage ---
S3_ENDPOINT_URL=http://127.0.0.1:9000     # empty in prod on AWS
S3_REGION=ap-south-1
S3_ACCESS_KEY=change-me
S3_SECRET_KEY=change-me
S3_PUBLIC_BUCKET=wiq-public
S3_PRIVATE_BUCKET=wiq-private
PUBLIC_MEDIA_BASE_URL=http://127.0.0.1:9000/wiq-public

# --- seed ---
SEED_DATA_DIR=../fitzone-design/data
DEMO_PASSWORD=                            # dev/staging --with-demo only

# --- email (phase 1; D-5) ---
EMAIL_BACKEND=console                     # console | smtp (ARCHITECTURE §10.1)
SMTP_HOST=                                # + SMTP_PORT, SMTP_USERNAME, SMTP_PASSWORD, SMTP_FROM,
                                          #   SMTP_SECURITY, SMTP_TIMEOUT_S (.env.example)

# --- social sign-in (phase 1b; D-7) ---
GOOGLE_CLIENT_ID=
GOOGLE_CLIENT_SECRET=
GOOGLE_REDIRECT_URL=
APPLE_CLIENT_IDS=

# --- AI coach (phase 6; D-2: Groq through LangChain) ---
# AI_API_KEY=change-me                    # unset: FakeAI in dev/test, 503 coach_disabled in staging/prod
# AI_MODEL=openai/gpt-oss-120b
# (the limits are the admin-editable `coach` configuration key, not env)

# --- subscriptions (phase 8; D-4) ---
PLAY_PACKAGE_NAME=
PLAY_SERVICE_ACCOUNT_JSON=
PLAY_PUBSUB_AUDIENCE=
APPSTORE_ISSUER_ID=
APPSTORE_KEY_ID=
APPSTORE_PRIVATE_KEY=
APPSTORE_BUNDLE_ID=
APPSTORE_ENV=sandbox

# --- observability (phase 11; D-13) ---
SENTRY_DSN=
```

### 0.6 `Makefile` targets

| Target | Runs |
|---|---|
| `make up` / `make down` | `docker compose -f docker/docker-compose.yml up -d --wait` / `down` |
| `make dev` | `uv run uvicorn app.main:app --reload --port 8000` |
| `make worker` | `uv run arq app.worker.main.WorkerSettings --watch app` |
| `make migrate` | `uv run alembic upgrade head` |
| `make revision m="…"` | `uv run alembic revision --autogenerate -m "$(m)"` |
| `make seed` / `make seed-demo` | `uv run python -m app.seed load` / `… load --with-demo` |
| `make lint` | `uv run ruff check . && uv run ruff format --check .` |
| `make fmt` | `uv run ruff format . && uv run ruff check --fix .` |
| `make type` | `uv run mypy app` |
| `make test` | `uv run pytest --cov=app` |
| `make check` | lint + type + test (what CI runs) |
| `make openapi` | writes `docs/openapi.json` |

### 0.7 `.pre-commit-config.yaml`
ruff (lint + format), mypy (local hook via `uv run`), `check-yaml`, `end-of-file-fixer`, `detect-private-key`,
`check-added-large-files`, and a local hook that fails if any file named `.env` (other than `.env.example`) is
staged. (The repo's own `.claude/hooks/format.sh` already runs `ruff format` on edited files.)

### 0.8 Files to create
`pyproject.toml`, `uv.lock`, `.python-version`, `.env.example`, `.gitignore`, `Makefile`,
`.pre-commit-config.yaml`, `alembic.ini`, `alembic/env.py` (async, reads `Settings`), `docker/docker-compose.yml`,
`docker/initdb/01-init.sql`, `docker/Dockerfile` (multi-stage, `python:3.12-slim`, non-root user, `uv sync
--frozen --no-dev`), `app/main.py` (create_app + `/healthz`, `/readyz`), `app/core/config.py`,
`app/core/logging.py`, `app/db/base.py`, `app/db/session.py`, `tests/conftest.py`, `tests/test_health.py`,
`.github/workflows/ci.yml` (lint + type + test with service containers; see Phase 11).

### 0.9 Tests
`test_health.py`: `/healthz` 200; `/readyz` 200 with DB + Redis up, 503 with Redis stopped (fixture).
`test_config.py`: missing required env var → clear startup error; `ENV=prod` with `JWT_KEYS` placeholder → refuses
to start.

### 0.10 Done when
```bash
make up && make migrate && make check
curl -s localhost:8000/readyz        # after `make dev`: {"status":"ok","db":"ok","redis":"ok","migrations":"ok"}
```
All three green, output pasted into the phase report.

**Unlocks:** nothing user-visible yet.

---

## Phase 1 — Core and auth (2 days)

**Status 2026-12-10: DONE.** Three review rounds (backend-reviewer, security-auditor PASS, api-contract-tester); final verify by the orchestrator: `alembic check` clean, `make check` 187 passed (99%), contract 45 passed + 1 xfail (admin `userId`, admin-side fix), layer check OK. History of the first build below.
Verified: migration `0001_auth` round-trip OK, `alembic check` clean, `make check` lint + mypy + 97 passed (98%
coverage), `pytest -m integration -k auth` 44 passed, layer check OK, live curl smoke (register → console code →
verify → login → `/me` → refresh → reuse 401 `token_reused` → logout). Differences from the plan below: OTP rules
from the user (ARCHITECTURE §6.1 "OTP codes": 10-min codes, 60 s cool-down, 5 sends/h); verify/reset limits
20/h per IP + 10/h per email; RBAC matrix read in place at startup; `core/i18n.py` and the `idempotency`
dependency move to the phases that first use them (2 and 3); `google_id`/`apple_id` clients stay in phase 1b;
`profiles.active_plan_id` waits for `workout_plans`; admin-list and purge indexes wait for their queries.

**Fix round 2026-12-10** (review findings + user rules): password set on the code screen (D-21
option A, rounds 2–3: register stores only the email; verify-email stores password, profile and consents;
unverified login = wrong password; verified accounts refuse verify codes), one `code_invalid` answer, attempt claimed before the compare, instant sign-out
(`revoked_fam:{fam}` in Redis), login pauses per IP+email and per email, logout with an expired access token,
password-change limit, Argon2 off the event loop, required `ENV` + local-DB guard, `iss`/`aud` on JWTs,
`__Host-` cookies, docs and OpenAPI in dev only, nested log redaction + stdlib logs through structlog, arq
logger quiet, 415 / 405 / `{min,max}` contract fixes. All error codes and field keys in
`app/core/messages.py` (`ErrorCode`, `FieldError`, English text; `make messages` → `docs/messages.md`). Migration 0001 regenerated (unique-name convention).

**Goal.** People can register, verify their email, sign in, refresh and sign out; staff can sign in to the admin
with cookies; roles and owner-only access are enforced; errors, logs, request ids and rate limits work everywhere.

**Setup.**
- Packages: core list above (+ `google-auth` for 1b).
- Env: `JWT_KEYS`, TTLs, `EMAIL_*`, `LOG_HASH_SALT`, `ADMIN_ORIGIN`.
- Migration `0001_auth`: `users`, `user_roles`, `auth_identities`, `refresh_tokens`, `email_codes`, `profiles`,
  `user_settings`, `user_consents`, `audit_logs`, `app_config` (renamed `configuration` in `0006`).
- External: an email provider for real codes — **needs the user (D-5)**. Dev prints codes to the console;
  staging needs the real one. SMTP sender built 2026-12-10 (`aiosmtplib`), so the provider only needs
  `SMTP_*` settings.
- **1b (Google/Apple sign-in)** — needs your Google Cloud OAuth client IDs and Apple Developer Sign in with Apple
  set-up (**needs the user, D-7**). Can ship after phase 3 if the accounts aren't ready.

**Files.** `app/core/{security,permissions,errors,i18n}.py`, `app/middleware/{request_id,access_log,security_headers}.py`,
`app/api/deps.py` (current_user, require_perm, rate_limit, idempotency), `app/api/v1/{auth,users,meta}.py`,
`app/models/auth.py`, `app/schemas/{auth,me,errors}.py`, `app/repositories/{users,tokens,codes,audit}.py`,
`app/services/{auth,users,audit}.py`, `app/clients/{email,google_id,apple_id}.py`, `app/worker/main.py`
(`send_email` job), `scripts/create_staff.py` (CLI to make the first admin: `uv run python -m scripts.create_staff
--email … --role admin`; prompts for the password).

**Endpoints.** API.md §3 (auth), §5 `/v1/me`, `/v1/me/profile`, `/v1/me/settings`, `/v1/me/consents`,
§17 `/v1/meta/app-config`.

**Tests.**
- Unit: Argon2 hash/verify/rehash; JWT encode/decode/expired/wrong kid/key rotation; refresh rotation and **reuse
  revokes the family**; email code hashing, expiry, 5-attempt lock; RBAC matrix equals `admin_demo.json
  roles.matrix`; error handler output shape for each error class; log redaction (token, password, code never in
  captured logs).
- Integration (real Postgres + Redis): register → 202 (also for an existing email, which sends the notice email
  instead) → verify → tokens; login wrong password = unknown email response (same body, similar timing); unverified
  login → 401 like a wrong password (D-21); suspended → 403 `account_suspended` on login and on any call with an old access
  token; logout revokes; refresh after logout → 401; rate limit on login → 429 with `Retry-After`; admin login sets
  cookies; admin write without CSRF header → 403; non-staff on admin login → 422 `not_staff`; under-18 → 422.
- Permission: a test walks every registered route and asserts each `/v1/admin/*` route has `require_perm`, and
  every route not marked public needs a token.

**Done when.**
```bash
make check                                    # all green
uv run pytest tests -m "integration" -k auth  # pasted output
```

**Unlocks.**
- Flutter (needs your OK to add **`dio`** and **`flutter_secure_storage`** — both new packages): real
  register / verify / sign-in / reset / sign-out replace the labelled mocks (pending.md #13); tokens in secure
  storage; a 401 → "sign in again" path already exists in the sync engine (`signInAgain`).
- Admin: `NEXT_PUBLIC_WORKOUTIQ_API=http`; write `src/shared/lib/api/http/client.ts` for `auth.*` (FEATURES.md
  "Replacing the mock"); add the API origin to the CSP `connect-src`.
- Content-curator: add the error/message copy keys from API.md §2 to `copy_states.json` / `copy_admin.json`.

---

## Phase 2 — Catalogue and seed (1.5 days)

**Status 2026-12-10: DONE after fix round 1** (backend-reviewer, security-auditor, api-contract-tester findings fixed; security re-check PASS; orchestrator verify: make check 395 passed (98%), contract 150 passed + 2 xfail (admin userId, phone Exercise.media)). Verified on an isolated DB and on the test DB: `alembic` round trips (-1 and base) + `check` clean; `make seed` 1935 inserted then "0 inserted, 0 updated, 0 removed"; `make check` 395 passed + 2 xfail (admin `userId`, phone `Exercise.media`: other apps), 98%; contract 150 passed + 2 xfail; layer check OK; live smoke (single session + new-sign-in email, cache keys, 422s). Deviations: `app/seed/read.py` added; DATA_MODEL widened plan `reps` to 40 chars and made `hindi_name` nullable (data has both); no Hindi trigram index (alembic can't compare expression indexes); `popular=` not built (needs Phase 3 data). Same day: refresh tokens moved to one row per user with one hash (ARCHITECTURE §6.2, `0001` edited in place); catalogue cache in its own Redis (`CACHE_REDIS_URL`).

**Goal.** The catalogue lives in Postgres, loaded from `fitzone-design/data/*.json` without copying it, and is
served read-only to the phone in English and Hindi, fast and cached.

**Setup.** Env `SEED_DATA_DIR`. Migration `0002_catalogue`: every table in DATA_MODEL.md §2 (incl. `media_files`
and `media_uploads`, which `exercise_media` points at), §3 (`workout_plans` and its helper tables), §8 foods tables
(`nutrition_foods`, `food_portions`, `meal_plans`, `meal_plan_items`), `subscription_products`, `featured_items`,
and the `profiles.active_plan_id` foreign key (the column waits for `workout_plans`). Answer **D-17** (catalogue
ids) first.

**Files.** `app/seed/{__main__,load,schemas,report}.py` (Pydantic models per JSON file, one transaction, upsert by
key, admin-edit protection, Hindi overlays, `--with-demo`, `--check` = validate only), `app/models/catalogue.py`,
`app/schemas/catalogue.py`, `app/repositories/catalogue.py`, `app/services/catalogue.py` (filters, search,
cache, ETag), `app/api/v1/{muscles,anatomy,exercises,equipment,programs,nutrition}.py` (read parts).
**2026-12-12 (DECISIONS D-22):** `anatomy.py` and the 3D model tables are removed (migration `0021`); the body
data snapshot `GET /v1/catalog` (`app/api/v1/catalog.py`) is added, checked against the seed files in both
languages (`tests/contract/test_catalog_snapshot.py`).

**Endpoints.** API.md §6; §7 `GET /v1/programs*`; §10 `GET /v1/nutrition/foods*`, `/meal-plans`; `/v1/meta/catalog`.

**Tests.**
- Seed: loads every file with zero errors; counts equal the JSON (muscles 44, exercises 77, mappings 407, foods 40,
  programs 13, equipment 10, groups 9, categories 10 — today's numbers, read from the files, not hard-coded);
  running twice changes nothing; an admin-edited row is kept; a broken file (fixture copy with a bad id) writes
  nothing; `--with-demo` refused when `ENV=prod`.
- **Mapping tests (spec §30):** every exercise has ≥1 primary muscle; every `exercise_muscles` row points at real
  ids; `GET /v1/muscles/{id}/exercises` equals the JSON mapping for every muscle; every anatomy mesh maps to a real
  muscle and each mesh is used once.
- API: filters (`muscle`, `equipment`, `difficulty`, `category`), search ("bench" finds bench press; a typo still
  finds it), pagination stable, `Accept-Language: hi` returns the overlay and falls back to English for missing
  fields, ETag 304, drafts never returned, premium program body needs Premium.

**Done when.**
```bash
make seed && make seed  # second run: "0 inserted, 0 updated"
make check
curl -s 'localhost:8000/api/v1/muscles/biceps_long_head/exercises' | head -c 400
```

**Unlocks.**
- Flutter: optional refresh of catalogue data from the API with ETag, keeping the bundled copy as the offline
  baseline (no change needed to keep working).
- Admin: read screens (exercises, muscles, programs, foods, anatomy) can read from the API (writes come in phase 9).

---

## Phase 3 — Workouts sync, honouring the Flutter contract (1.5 days)

**Status 2026-12-10: DONE.** Reviews: backend-reviewer + security-auditor CHANGES → fix round 1 → security re-check PASS; api-contract-tester drift is phone-side only (10 strict xfails, flutter-engineer). Orchestrator verify: make check 526 passed (98%), contract 185 passed + 12 xfail, layer check OK, pip-audit on the locked deps: no known vulnerabilities.
Verified on a scratch DB (dropped afterwards) and the test DB: `alembic` round trips (base and -1) + `check` clean;
`make check` 475 passed + 2 xfail (admin `userId`, phone `Exercise.media`: other apps), 98%; contract 157 passed +
2 xfail; layer check OK; EXPLAIN (ANALYZE, BUFFERS) of every hot path on 1,001 users / 10,500 workouts / 210k sets
(index scans only; history page 0.7 ms, PR rebuild read 12 ms, upload 6 statements); live smoke (upload, retry,
edit, list, PRs, cross-user 404). Fixtures are hand-written and temporary until the Flutter step 1 lands.
Deviations: no `ended_at` column; set `client_uuid` nullable for skipped sets; packages fastapi-pagination,
sqlakeyset, babel and limits (user decisions 2026-12-10) replace our pagination, Accept-Language parsing and Lua
rate limiter.
Fix round 1 (2026-12-10, all three reviews): replay cache keeps only body hashes (answers read back from the DB);
one lock per workout for C1/C2/C3 (redis-py `Lock`); keys from the parsed uuid; emails on their own arq queue and
worker; progress rebuilds collapse per person (revision counter) and share an advisory lock with sync writes;
`hide_parameters`; history times bounded to [2000, 2100); C2 keeps the 60 × 100 bounds; `progress_records
(exercise_id)` index; rate-limit keys `rlw:`; 50 workout writes per person per day (user decision). Reviews pending
again.

**Goal.** The phone's existing sync engine works against the real server with no change to its paths, payloads or
status rules (API.md §4), with no duplicates on retry.

**Setup.** Migration `0003_workouts`: `user_workouts`, `workout_exercises`, `workout_sets`, `progress_records`,
`recovery_logs`, view `workout_history`. Redis idempotency replay.

**Files.** `app/api/v1/workouts.py`, `app/api/v1/privacy.py` (C4 only for now), `app/models/workouts.py`,
`app/schemas/workouts.py` (WorkoutUpload, SetUpload, bounds), `app/repositories/workouts.py` (bulk upsert with
`ON CONFLICT`), `app/services/workouts.py` (create-or-replace, set reconcile, ownership), `app/services/progress.py`
(PR rules from progress.json), `app/worker/jobs/progress.py`, `tests/contract/fixtures/`.

**Endpoints.** C1, C2, C3, C4 (API.md §4.1), `GET /v1/workouts`, `GET /v1/workouts/{client_uuid}`.

**Tests.**
- **Contract (against the Flutter payloads):** fixtures are the JSON that `SyncService.payload()` produces. Step 1
  (this phase, flutter-engineer): add a Flutter test that writes `payload()` output for a set of saved workouts
  (manual, camera with corrected + auto_reps, skipped set, bodyweight 0 kg, timed exercise, null routine) to
  `workoutiq-mobile/test/fixtures/sync/*.json`. Step 2: the backend tests read those files **in place** and post
  them to C1/C2. Every fixture must return 2xx. Until step 1 exists, hand-written fixtures copied from
  `sync_service.dart` are used and marked temporary.
  *Changed 2026-12-16:* the phone writes one `requests.json` instead, copied to `tests/fixtures/phone_sync/`; the
  workouts in `tests/contract/fixtures/sync/` stay hand-written.
- Idempotency: same C1 three times → one row, same `id`; concurrent duplicates (two tasks) → one row; same key with
  an edited body → replaced; C2 removes a set that disappeared; C3 twice → 204 both times.
- Validation: each bound in API.md §4.3 just inside (2xx) and just outside (422 with the right field path);
  unknown exercise id → 422; `done=false` with reps → 422; path/body uuid mismatch → 422.
- Ownership: user B can't read, replace or delete user A's workout (404 on read, and a PUT by B with A's client_uuid
  creates B's own row, never touches A's).
- Status mapping: a fake outage returns 503; rate limit returns 429; expired token 401.
- Privacy: the captured log lines of a full sync contain none of kg, reps, notes or heart rate.

**Done when.**
```bash
make check
uv run pytest -m contract -v           # every Flutter fixture listed and passing
```

**Unlocks (Flutter, needs your OK for `dio`, same as phase 1).**
- `HttpSyncApi implements SyncApi` replaces `NoServerSyncApi` behind a build flag; map 2xx/401/403/413/422/429/5xx
  as in API.md §2 and §4.6.
- Set an upper bound for kg (≤1000) and reps/seconds (≤3600) in `awSetErrors` so the app can never save what the
  server rejects.
- Make sure demo/sample workouts are never queued for upload (the payload has no `sample_data` flag).
- The "Saved on this phone" copy gaps (pending.md "Content & copy", milestone 6 copy gaps) now need their
  "synced" variants live.

---

## Phase 4a — Imports and heart rate (0.5–1 day)

**Status 2026-12-10: DONE (security PASS; fix round 1).** Fix round 1: the switch records the heart-rate consent
(`user_consents` kind `heart_rate`, version + time; off sets `withdrawn_at`, same transaction); C6 `imported` id
is `{platform}:{record id}`; `health_day` (500/24 h, decided) counts only valid, allowed uploads; `sync_limit`
shared in `deps.py`; race tests wait on `pg_stat_activity` instead of a sleep. Re-verified on a scratch DB:
round trips + `check` clean, `make check` 616 passed + 18 xfail (98%), `-k "imports or heart_rate"` 86 passed +
6 xfail, contract 207 passed + 18 xfail, layers OK, live smoke (consent given/withdrawn, two platforms = two
summaries, four 422s left `rlw:health_day` unchanged). First round: D-16 decided (switch off by default, 422 `hr_sync_off`, off deletes
the server copies; kept until the person or the account deletes them). Verified on a scratch DB (dropped
afterwards): `alembic` round trips (base and -1) + `check` clean; `make check` 602 passed + 15 xfail (98%);
`-k "imports or heart_rate"` 72 passed + 3 xfail (phone-side drift); contract 199 passed + 15 xfail; layer check
OK; EXPLAIN (ANALYZE, BUFFERS) of every new hot path on 1,001 users / 10,500 workouts / 10,500 imports / 15,800
summaries (index scans; lists 0.02–0.5 ms); p50/p95 C6 6.8/10.1 ms, C9 5.7/6.5 ms, lists ≤ 4.6/5.2 ms; live smoke
(switch, link either order, repeats, merge ownership, switch-off, C5, cross-user 404, logs: 0 bpm values or ids).
Deviations: summaries and imports refer to workouts and records by the phone's ids (no `user_workout_id`,
`imported_workout_id` or `overlaps_workout_id` FKs; `overlaps_workout_client_uuid` instead), so any upload order
works with no linking code; `device_name` text(248); C6/C9 have no replay cache or lock (single upserts); the
switch-off race is closed by a share lock on the settings row; a 500 / 24 h `health_day` cap on C6 + C9 (default,
cheap to change). No new packages.

**Goal.** Imported workouts and heart-rate summaries reach the account under the person's switches, and the three
deletion scopes work.

**Setup.** Migration `0004_imports_hr`: `imported_workouts`, `heart_rate_summaries`. Answer **D-16** (keep the
heart-rate switch default off).

**Files.** `app/api/v1/{imports,heart_rate}.py`, `app/models/imports.py`, `app/schemas/imports.py`,
`app/services/{imports,heart_rate}.py`.

**Endpoints.** C5, C6, C7, C8, C9, `GET /v1/imported-workouts`, `GET /v1/me/heart-rate`.

**Tests.** C6 refused (422 `hr_sync_off`) while the switch is off; turning it off deletes server copies; C6 before
the workout exists, then C1 → linked; C9 twice → one row; `merge` + `overlaps_workout_client_uuid` links the
workout; C5 removes imports and their merged heart rate; duplicates per (platform, record id) only; Flutter
fixtures for `ImportedWorkout` and `HeartRateSummary` JSON; no heart-rate value in logs.

**Done when.** `make check` and `uv run pytest -k "imports or heart_rate" -v`.

**Unlocks.** Flutter: `uploadHeartRate` and imported-workout upload (new call C9) in `HttpSyncApi`; the
"Save heart rate to your account" switch becomes real.

---

## Phase 4b — Activity (1 day; after the phone's Activity tab, pending.md #1, #2, #4)

**Status 2026-12-10: DONE (security fix round 1).** Built from the spec before the phone's tab (user decision), to the
API.md §9 "Flutter contract". D-8 option A: migration `0005_activity` has four tables, not seven —
`activity_daily_summaries` (one row per person, local day and metric), `activity_sessions`, `activity_goals`,
`connected_health_sources` — plus `user_settings.activity_to_account` and the `activity` consent kind. Dropped
for option A: `activity_records`, `health_sync_logs`, `health_sync_cursors` and the `aggregate_activity_daily`
job (no `app/worker/jobs/activity.py`): the phone sends the platform's daily totals and the summaries are read
in two indexed queries. Added: `GET /v1/activity/monthly-summary` (spec §8 monthly charts) in place of
`GET /v1/activity/records`. Verified: migration round trips (base and -1) + `alembic check` on a scratch DB, dev
and test DBs at head with `alembic check` clean; `make check`; `pytest -k activity`; contract tests; layer check;
EXPLAIN plans and p50/p95 on 903k day rows; live smoke (switch, consent, dedupe, not granted, IST/UTC week,
switch off, 404, log grep).

**Goal.** Activity spec §6–7 tables and endpoints, storing only what the person allowed.

**Setup.** Migration `0005_activity`: the seven activity tables + `connected_health_sources`. Answer **D-8**
(raw records vs daily totals).

**Files.** `app/api/v1/activity.py`, `app/models/activity.py`, `app/schemas/activity.py`,
`app/services/activity.py`, `app/worker/jobs/activity.py` (`aggregate_activity_daily`).

**Endpoints.** API.md §9.

**Tests.** Unit conversions; NULL vs 0 ("no data" never becomes 0); dedupe on re-upload; a metric not in
`granted_types` → rejected row; imported strength workout not double-counted in activity totals; disconnect with
`delete_data=true` removes everything except goals; weekly summary across a DST-free IST week and a UTC user.

**Done when.** `make check` and `uv run pytest -k activity -v`.

**Unlocks.** Flutter: Activity tab "Check now" can upload; the coach can use activity summaries later (pending.md #6).

---

## Phase 5 — Profile data: routines, favourites, nutrition, measurements, progress, recovery (2 days)

**Status 2026-12-10: DONE; fix round 1 done (review, security and contract findings, user decisions on the photo caps, `webp_quality`, `free_progress_ranges` and dropping `recovery_logs`).** Built with the user's D-19, D-14 and D-12 decisions; shared upload
pipeline without ClamAV (ARCHITECTURE §11a); configuration defaults in code (`ensure_config_defaults`); product
settings moved into the table (`image_sizes`, `plans`, `uploads`, `limits.daily.new_meals`; docs/CONFIGURATION.md
plus a guard test). Pillow moved to the main dependencies (no `media` extra); `python-magic` added (needs
`libmagic1`). Recovery is computed on read (`recovery_logs` dropped by `0007`). Deviations in DATA_MODEL (`equipment_ids`,
`user_meals.quantity` ≤ 1000, `progress_photos` keys without `media_files`, `media_uploads` statuses / `reason` /
no `declared_name`).

**Goal.** Everything in the privacy page's "Saved to your account" group (sync_privacy.json storage `account`)
has a server home, so a second phone or a reinstall gets it back.

**Setup.** Migration `0007_personal`: `user_goals`, `favorite_exercises`, `user_meals`, `water_logs`,
`body_measurements`, `progress_photos` (custom routines use `workout_plans`, which exists from phase 2).
Answer **D-19** (free vs Premium limits). Pillow in the worker image.

**Files.** `app/api/v1/{programs,nutrition,measurements,progress,recovery}.py` (write parts),
`app/services/{routines,nutrition,measurements,progress,recovery,uploads}.py`, `app/clients/storage.py`,
`app/worker/jobs/{uploads,recovery}.py`.

**Endpoints.** API.md §5 goals / active program / avatar, §7, §10, §11, §12.

**Tests.** Routine PUT create-or-replace and delete; favourites idempotent; meal log totals equal the phone's
math (`nutrition_math.dart` cases reused as fixtures); water upsert per day; measurement upsert per date and
"at least one value"; photo upload flow with a real MinIO (presigned PUT, complete, EXIF/GPS stripped, thumbnail,
presigned GET only for the owner, other user → 404); **recovery parity** — the backend result equals the
phone/prototype result for the demo history at `progress.json as_of` (same rules, same data); PR parity the same
way; premium checks per D-19.

**Done when.** `make check` and `uv run pytest -k "nutrition or measurements or recovery or routines" -v`.

**Unlocks.** Flutter: sync for routines, favourites, food and water logs, weight and measurements (new
`SyncApi` calls, same queue pattern); progress and profile photo upload (pending.md #16).

---

## Phase 6 — AI coach (2 days)

**Goal.** The coach answers through the server with the key on the server, streams replies, checks red flags and
safety first, and can't run up an unbounded bill.

**Setup.** **Needs the user: D-2** (provider, account, key, budget). Env `AI_API_KEY`, `AI_MODEL`; the limits are
the `coach` configuration key. Packages `langchain-groq`, `sse-starlette`. Migration `0008_coach`: `coach_conversations`, `coach_messages`, `coach_usage_daily`.

**Files.** `app/api/v1/ai_coach.py`, `app/clients/ai.py` (interface + `FakeAI` + the chosen provider),
`app/services/coach/{guard,context,prompt,service}.py` (guard reads `coach.json` red_flag/safety patterns),
`app/models/coach.py`, `app/schemas/coach.py`.

**Endpoints.** API.md §13.

**Tests.** Every red-flag and safety case from `fitzone-design/tools/check_coach.py` (English, Hindi, Hinglish)
returns the fixed reply and makes **no** provider call; free user → 403; `coach_enabled=false` → 503; daily cap →
429/503 as specified; monthly budget stop; context contains no name, email, notes, heart rate or measurements
(assert on the prompt sent to `FakeAI`); stream framing (meta/delta/done) and a client disconnect mid-stream saves
what was sent; key never in logs or responses.

**Done when.** `make check` and `uv run pytest -k coach -v`; one manual streamed answer from the real provider on
staging (output pasted).

**Unlocks.** Flutter: the coach screen calls the server and drops the "Sample answer" path for Premium users
(pending.md #14); report a coach answer (D-18).

---

## Phase 7 — Notifications (0.5 day)

**Goal.** Notification settings follow the person across phones.

**Setup.** **D-3 = A** (user, 2026-12-11): every notification stays scheduled on the phone
(`flutter_local_notifications`, PLAN.md milestone 6 "Notifications"), which already covers spec §25; the server only
stores preferences. No push tokens, FCM, `push_devices` / `notifications` tables, worker job or `app/clients/push.py`.
Migration `0009_notifications`: `notification_preferences`.

**Files.** `app/models/notifications.py`, `app/schemas/notifications.py`, `app/repositories/notifications.py`,
`app/services/notifications.py`, `app/api/v1/notifications.py`.

**Endpoints.** API.md §14 (GET / PUT `/v1/notifications/preferences`).

**Tests.** Preferences round-trip; new users start with `enabled=false` and a GET writes nothing; 422 bodies; 401;
owner isolation; repeats; the six types and the defaults match notifications.json and copy_profile.json.

**Done when.** `make check`, `uv run pytest -k notifications -v`.

**Unlocks.** Flutter: preferences sync.

---

## Phase 8 — Subscriptions (2–2.5 days)

**Status 2026-12-11: BUILT on fake stores; reviews pending; the sandbox line of "Done when" is OPEN** (the user
has no store accounts yet; pending.md "Phase 8"). D-4 = A. Migration `0010_subscriptions` (round trip + `alembic
check` clean); `make check` 1646 passed, 2 skipped, 39 xfailed, 98%; `pytest -k subscriptions` 51 passed;
contract 401 passed + 39 xfail; layer check OK. Premium check: one EXISTS on `ix_subscriptions_user_id_status`
(0.04 ms, 3–4 buffers on 100k rows); verify p50 8 / p95 15 ms, `/v1/me` 3.7 / 5.7 ms. Packages:
`app-store-server-library` 3.1.2, `google-auth` 2.63.4. The access token's unused `plan` claim was removed.
**Fix round 1 (2026-12-11):** review findings fixed (refund revival, revoke-during-verify race, no transaction
held across store calls, per-row reconcile with a 10 min cron timeout, crossed-restore deadlock, refunds of older
renewals, per-proof restore limit, refused-only webhook limit, flat request bodies, `started_at`) and the user's
two decisions (sandbox purchases on prod only for the admin's `sandbox_purchase_accounts`; purchases tied to the
buyer's account). Migration `0011`. Waits on content-curator (`admin_demo.json` mirror) and admin-web-engineer
(types, strict xfail).
**Fix round 2 (2026-12-11):** an older store answer never overwrites a newer write (answers carry the database
time they were asked; verify, notifications and reconcile drop older ones); refunded / revoked rows of both stores
come back only with a later paid period (a Google refund while paused); a refund during a verify's store call makes
it ask once more; Google's webhook checks the token before the refused-call limit (a genuine push is never 429);
partial index for the lapse sweep (migration `0012`); Play acknowledgement documented (API.md §15).
**Fix round 3 (2026-12-11):** Apple REFUND_REVERSED reopens a refunded row (revoked stays final); a refund
notification always asks the store, so a purchase linked meanwhile never loses a still-paid period.

**Goal.** Premium comes only from a purchase the store confirms to our server; restore works; webhooks keep the
status right (spec §26: "Do not simulate successful payments").

**Setup.** **Needs the user: D-4** and store set-up — Google Play Console (subscription products, a service account
with the Android Publisher API, Real-time developer notifications to a Pub/Sub topic with a push subscription to
`/api/v1/webhooks/google-play`), App Store Connect (subscription group and products, an In-App Purchase key, App
Store Server Notifications V2 URL `/api/v1/webhooks/app-store`). Env `PLAY_*`, `APPSTORE_*`. Migration
`0010_subscriptions`: `subscriptions`, `subscription_events` (`subscription_products` exists from phase 2).

**Files.** `app/api/v1/subscriptions.py`, `app/clients/{play_billing,app_store}.py`,
`app/services/subscriptions.py` (entitlement state machine), `app/worker/jobs/subscriptions.py`
(`reconcile_subscriptions`), `app/api/deps.py` `require_premium`.

**Endpoints.** API.md §15.

**Tests.** State machine: purchase → active → cancelled (access until period end) → expired; grace and on-hold;
refund/revoke → premium off at once; duplicate webhook ignored; forged webhook (bad signature/OIDC) → 401 and no
change; a purchase token already linked to another account → 409; `require_premium` on coach/premium programs
flips with status; the phone can never set `plan` itself (mass-assignment test). Store APIs are faked in CI;
sandbox purchases checked by hand on staging.

**Done when.** `make check`, `uv run pytest -k subscriptions -v`, one sandbox purchase + restore on each store on
staging (screens or logs pasted).

**Unlocks.** Flutter: real purchase flow with `in_app_purchase` (new package, needs your OK) replaces the labelled
mock (pending.md #15). Admin: Subscriptions screen shows real rows (read-only).

---

## Phase 9 — Admin API (3–4 days)

**Built early (user request 2026-12-10):** the Config screen's API, `GET /v1/admin/config` and `PATCH
/v1/admin/config/{key}` (`app/api/v1/admin_config.py`, `MetaService`), on the `configuration` table (migration
`0006_configuration`: `app_config` renamed, keys limited to `ConfigKey`), with the new `client_names` and
`limits` keys (ARCHITECTURE §15). Phase 9 keeps it and adds the rest.

**Status (2026-12-11).** Parts 1–2 built: users, dashboard, audit, lookups, reports (admin and `POST
/v1/reports`), subscriptions (read only), exercises, mapping, muscles and groups, programs, foods, featured, the
role-matrix test and the admin contract test; migration `0013_admin` (the plan's `0011_admin`: user_reports,
`updated_by` on the other edited catalogue tables, admin list indexes, D-14 fields in `uploads`). **Parts 3–4 built the same day:** exercise media
(`admin_media.py`, `services/admin/media.py`, `services/video.py`: images re-encoded to WebP, videos probed and
re-encoded to MP4 by ffmpeg under prlimit) and 3D model versions (`admin_anatomy.py`,
`services/anatomy_versions.py`, `services/glb.py`: drafts, mesh mapping, accept-loss, publish / rollback / draft
delete, never-reused numbers, `upload_fixtures` parity); migration `0014_anatomy_mesh_order`; the worker's
`process_upload` picks the check by purpose; Docker target `worker` adds ffmpeg. **Fix round 1 for parts 1–2
(2026-12-11, migration `0015_admin_fix_round_1`):** deletes always archive (the seed never revives them; flag
`admin_edited_at`), global routine ids checked up front, `audit.view` + `user.view` (D-14), staff-only names in
audit lines, per-person report limit, locks against the featured/slug/suspend races, column-sized text limits,
one bracketed field-path style, 409 details (`featured`, `programs`, `usage`), `audit_logs` append-only trigger. Public links for the kept
files wait for the CDN (phase 11). **2026-12-12 (DECISIONS D-22):** the 3D model versions are removed again
(routes, `services/glb.py`, `services/anatomy_versions.py`, the GLB upload purpose, `uploads.glb_max_mb`; migration
`0021_remove_anatomy_models`): the phone and the admin ship the 3D body. Left: the admin's suite in http mode (admin-web-engineer). Routers are split per screen
(`admin_dashboard`, `admin_users`, `admin_reports`, `admin_subscriptions`, `admin_catalogue`, `admin_mapping`,
`admin_programs`, `admin_foods`, `admin_featured`); no `admin.py` aggregate and no `dashboard` worker job (the
counts take 2–60 ms on 100k users / 100k workouts).

**Goal.** Every `AdminApi` method has a real, role-checked, audited endpoint, so the admin switches from local
data to the API.

**Setup.** **D-14** (real upload limits). Migration `0011_admin`: `user_reports` (the other admin tables exist
from phases 1–2). `ffmpeg` (for `ffprobe`) in the worker image.

**Files.** `app/api/v1/admin.py` + `admin_{users,catalogue,mapping,anatomy,media,programs,foods,featured,reports,
subscriptions,config,dashboard}.py`, matching `services/admin/*`, `app/services/anatomy_versions.py` (draft,
mapping, accept-loss, publish, rollback, never-reused numbers), `app/services/glb.py` (reads mesh names from the
GLB JSON chunk; no extra package), `app/worker/jobs/{uploads,dashboard}.py`.

**Endpoints.** API.md §19 (all 60-odd rows) and the app-side `POST /v1/reports` (API.md §18). If phase 6 hasn't run
yet, `user_reports.coach_message_id` is added as a plain column and gets its foreign key in the coach migration.

**Tests (spec §30 "Admin": role validation, exercise CRUD, muscle mapping, asset management).**
- Role matrix: for **every** admin route × every role (admin, content_editor, support, user, anonymous) the
  expected 2xx/403/401 — generated from `roles.matrix`, so a matrix change updates the tests.
- Business rules from PLAN.md v0.9: locked deletes (exercise used by a program / custom routine / featured; food
  featured; program featured) → 409 with `details`; publish needs ≥1 primary muscle; no featured overlap; staff
  can't be deleted; no self-suspend; delete needs the typed email; mapping rejects mesh names not in that
  version's manifest and duplicates; publish blocked while a muscle that loses meshes has no decision; rollback;
  draft delete never reuses a version number.
- Uploads with the manifest fixtures from `anatomy_manifest.json upload_fixtures` (valid, missing, unknown,
  duplicates, renamed) give the same results the admin's mock gives today.
- Audit: every write creates one `audit_logs` row with actor, role, action, target; `audit_logs` can't be updated
  or deleted by the app's DB role.
- **Admin contract:** responses validate against JSON fixtures generated from the admin's TypeScript types
  (`admin.ts`, `api/types.ts`) by a small script in the admin repo.

**Done when.** `make check`, `uv run pytest tests/admin -v`, and the admin's own test suite passing in `http` mode
against a local API (`NEXT_PUBLIC_WORKOUTIQ_API=http npm test` — admin-web-engineer).

**Unlocks.** Admin: `http/client.ts` for every namespace; `IS_DEMO` off in production builds; Review tools hidden;
`DashboardData.sample` typed `boolean`; upload progress via XHR to the presigned URL. pending.md "Backend & admin"
items (no delete UI for muscles/programs, upload limits) get their real answers.

---

## Phase 10 — Export, delete, DPDP (1–1.5 days) — launch gate

**Goal.** A person can download everything the server holds about them and delete their account for real; the
rules for keeping and deleting data are enforced by jobs.

**Setup.** **D-9** (retention), **D-11** (grievance contact). Migration `0012_privacy`: `data_exports`,
`deletion_log`. Private-bucket lifecycle rules (staging 1 day, exports 1 day).

**Files.** `app/api/v1/privacy.py` (rest of it), `app/services/{export,account_deletion,retention}.py`,
`app/worker/jobs/{export,purge}.py`, `docs/runbooks/restore.md` (re-apply `deletion_log` after a restore),
`docs/runbooks/breach.md` (draft for legal review).

**Endpoints.** API.md §16.

**Tests.** Export contains exactly the whitelisted fields (a test lists every key and compares with
`sync_privacy.json export_fields` minus phone-only groups) and nothing of another user; deleting an account:
login fails at once, tokens dead, after `purge_account` **no row in any table** has the user id (a test queries
every table with a `user_id` column, found from the metadata), objects under `users/{id}/` gone, `deletion_log`
row present, audit row present; retention cron removes expired tokens/codes/staging/exports; account deletion with
an active subscription warns that the store subscription must be cancelled in the store.

**Done when.** `make check`, `uv run pytest -k "export or deletion or retention" -v`.

**Status 2026-12-12: BUILT, reviews pending.** The user decided D-9 (the proposals; `retention` config key; inactive
accounts never deleted) and D-11 (`grievance_contact` object, production refuses to start while it is empty;
`python -m app.seed --set`). Migration `0017_privacy` (the plan's `0012`): `data_exports`, `deletion_log`, one index
per retention sweep, an audit trigger that allows DELETE only of rows older than 2 years, and the `retention` key.
Verified on a scratch DB: round-trip -1 OK, `alembic check` clean, layer check OK, `-k "export or deletion or
retention"` 32 passed, `make check` 2080 passed + 73 strict xfails (new: admin types and admin_demo.json
`retention`, owners admin-web-engineer / content-curator), 98%. EXPLAIN on 200k–300k rows: every sweep batch
uses its index, 3–12 ms per 1000 rows. Not built: the orphan heart-rate summary sweep (phase 11) and the bucket
lifecycle rules (phase 11).

**Fix round 1 (2026-12-12):** security H1/M1–M3/L1/L2/L5/L6, review S1–S4 and N1–N11, contract items, and the
user's decisions (staff notes erased, `account_deleted` notice email, `DELETE /v1/me/coach-chats`, the export's own
format `workoutiq-server-export`, logs 30 days + 1 year archive). Migration `0018_audit_no_truncate`. Verified on a
scratch DB: round-trip -1 OK, `alembic check` clean, layers OK, `make check` 2139 passed, 5 skipped (MinIO; the
5 S3 tests pass against a local MinIO), 76 xfailed, 98%.

**Unlocks.** Flutter: Settings → Data export can include the server copy; Delete account calls `DELETE /v1/me`;
the privacy policy screen shows the DPDP notice and grievance contact from `/v1/meta/app-config` (pending.md #18,
text needs legal review).

---

## Phase 11 — Hardening, deploy, CI/CD, backups (2–3 days)

**Status 2026-12-12: built locally, review fix round 1 done (re-review pending); not deployed** (no AWS account, domain or GitHub repo yet;
DECISIONS D-1, D-13, D-20 decided by the user). Built:
- CI `.github/workflows/ci.yml` (lint, types, migration round-trip + `alembic check`, tests with the 85 %
  `services/` coverage floor, `docs/openapi.json` up to date, pip-audit, gitleaks, image builds; fitzone-design
  checked out at `fitzone-design.ref`) and CD `deploy.yml` + `infra/deploy.sh` (OIDC to AWS, images tagged with
  the SHA, migrations as a one-off task, staging smoke test of `/readyz` and a sign-in, production on a `v*` tag
  after approval, first-deploy roles step).
- OpenTofu `infra/` (`global`: ECR, GitHub OIDC deploy roles, budget; `modules/workoutiq` + `envs/staging|prod`:
  VPC with isolated subnets, RDS 16 with 14-day PITR, two ElastiCache Redis, S3 private/media/backups/logs with
  the lifecycle rules, CloudFront, ECS services api/worker/email-worker/video-worker/encoder, one-off tasks,
  weekly backup schedule, Secrets Manager, ALB + ACM, logs 30 days + 1-year Glacier archive, metric filters,
  alarms, dashboard). Not validated: no `tofu` binary on this machine.
- The video encoder in its own container (`app/encoder.py`, `app/clients/video_encoder.py`, `VIDEO_ENCODER_URL`),
  Sentry with scrubbing (`app/clients/error_tracker.py`), queue-depth reports, the orphan heart-rate sweep
  (migration `0020`), `FORWARDED_ALLOW_IPS=*` refused online, every placeholder secret refused online.
- Database role split (`scripts/db_roles.py`, test as a non-owner role), backups (`scripts/backup.sh`, docker target
  `backup`), restore (`scripts/after_restore.py`, `scripts/restore_drill.sh`, runbook rewritten), load test
  (`loadtest/locustfile.py`, `scripts/loadtest_users.py`), security walk-through (docs/SECURITY.md).

**Local results (not staging numbers):** load test, 200 phones for 2 minutes against one uvicorn process with
Locust on the same machine: 26 248 requests, **0 failures**, 219 req/s; server p50/p95 (access log): catalogue
lists 15/74 ms, exercise detail 14/66 ms, history 27/149 ms, sync C1 68/910 ms, C2 (40 sets) 73/850 ms (one
saturated process; a single phone: C1 64 ms, C2 30 ms). Restore drill: dump 4.8 MB, 201 accounts restored, the 5
deleted after the dump closed again and purged, PASS. Schemathesis 4.35 (`--checks all`, 8 minutes, 174
operations, ~81 000 cases): the first run found a real 500 (a catalogue or history `cursor` with non-ASCII
characters: `b64decode` raises a plain ValueError, which pydantic turned into a 500), fixed in
`app/core/pagination.py` with tests; the re-run has **no 500**. What it still lists, all by design: the two store
webhooks answer 503 `store_unavailable` with no store set up (dev); 13 "schema-valid request rejected" (rules the
schema can't say: email format, password length, opaque cursors, the activity-goal maximum from the settings);
4 "undeclared method" (a path parameter matches a literal segment, e.g. `DELETE /progress-photos/uploads` is
`DELETE /progress-photos/{id}`, so it answers 401 before 405).

**Review fix round 1 (2026-12-12).** User decisions recorded in DECISIONS D-1 (one AWS account, locked down;
encoder S3 locked to our buckets; a restore signs everyone out). B1 `/readyz` is 503 only for the database or
Redis (migrations reported, `migrations_not_at_head` → a 15-minute alarm, smoke tests require `ok`); B2 a re-run
deploy skips images already pushed; the deploy workflow calls `ci.yml` and staging needs it, production checks the
commit's main-branch deploy run and deploys the `staged-<sha>` digests (DEPLOY.md "How a release is fenced");
`deploy.sh` copies the template revisions OpenTofu lists in SSM, checks each rollout `COMPLETED` on the registered
ARN and pins the backup schedule; `infra/tag_images.sh`; ECR keeps `release-*`; media bucket AES256 and CloudFront
on its own domain with TLS 1.2; S3 endpoint policy; the video worker's own security group; the encoder refuses a
second request (503) and the worker reads its answer capped and checks it; Sentry allow-list + route template;
`verify-full` with the RDS CA bundle; a read-only `workoutiq_backup` role for `pg_dump` (password via env),
`set -euo pipefail`, read-back with `pg_restore --list`, failed-backup EventBridge alarm; `scripts/after_restore.py`
(renamed from `restore_deletions.py`: also ends every session and matches staff to live); `https://` admin
origin required online; pins as placeholders with the CI gate `scripts/check_pins.py` and Dependabot. Results:
`make check` 2239 passed, 17 skipped (test_db_roles skips cleanly on a login without CREATEROLE), 98 %; the
role-split and restore tests on a superuser cluster 17 passed; orphan heart-rate sweep on 1 M summaries
1712 ms / 2.67 M buffers → 74 ms / 85 k buffers (window 30–37 days); restore drill with the backup role and a
live database that deleted 5 accounts, removed one admin role and suspended one support account: 5 purged, 195
sessions ended, 2 staff changes, PASS.

**Review fix round 2 (2026-12-12, last).** User decision (DECISIONS D-1 notes, restore runbook): after a restore
every account takes `email`, `password_hash` and `status` from the live database, staff also their role.
Security H-1/L-1: production deploys only the digests the commit's main-branch push run recorded when it built
them (`infra/build_images.sh`: buildx `--metadata-file`, `--provenance=false`, artifact `image-digests`, a
first attempt refuses an existing `<sha>` tag; `infra/release_digests.sh`; `infra/tag_images.sh` checks every
tag against the record before tagging anything; `deploy.sh` takes a digest folder); DEPLOY.md "How a release
is fenced" corrected (both roles can write tags; the gates are the reviewer with prevent self-review and a
`v*` tag ruleset; L-2 staging tasks in prod subnets documented). M-2: BuildKit image, uv and pip-audit
pinned; `check_pins.py` reads lowercase `from`, `RUN --mount=…from=`, job/service containers, flow style,
`*.yaml`, BuildKit, uv and `uvx`. L-3: backups read back in full (`pg_restore --file=/dev/null`) from
`incoming/` before moving to `weekly/`, plus a 7-day no-backup alarm. L-4: the encoder's answer gets the MP4
box walk. Nits: `workoutiq_backup` can't create temp tables (TEMPORARY revoked from PUBLIC; `lo_create`
noted), gitleaks permissions and Dependabot secret. Results: `make check` 2255 passed, 5 skipped, 75 xfailed,
98 % (superuser cluster, role tests included); infra scripts against stub `aws`/`gh`/`docker`: 16 cases
(forged `<sha>`, `staged-<sha>`, fork/manual/other-workflow runs) as expected; a dump with corrupted table data
passes `pg_restore --list` but is refused by the full read and never reaches `weekly/`; restore drill with a
live database that deleted 5 accounts, removed one admin role, suspended a staff and a plain account and
changed a password: 5 purged, 195 sessions ended, 3 accounts and 1 role matched to live, 0 accounts differing
from live, PASS.

**Goal.** Staging and production run the same images, deploys are automatic to staging and approved to production,
backups are tested, and the security and load checks pass.

**Setup.** **D-1** (host + region), **D-13** (error tracker), D-20 (GitHub). Accounts on the chosen host
(**needs the user**), domain + DNS (**needs the user**), TLS certificates (managed by the host).

**Work items.**
1. **CI (GitHub Actions)** — `.github/workflows/ci.yml` (started in phase 0): on every push/PR: checkout this repo
   **and** the `fitzone-design` repo at a pinned ref (seed data + rules; D-20), `uv sync --frozen`, `make lint`,
   `make type`, Postgres 16 + Redis 7 service containers, `alembic upgrade head`, `alembic check` (no missing
   migration), `pytest --cov` (fail under 85 % for `services/`), `make openapi` and fail if `docs/openapi.json`
   changed without being committed, `pip-audit`/`uv` vulnerability check, gitleaks secret scan, Docker build.
2. **CD** — `deploy.yml`: on merge to `main` build and push the image (tag = git SHA), run migrations as a one-off
   task, deploy api + worker to **staging**, smoke test `/readyz` and a sign-in. Production: same image, manual
   approval on a release tag. Migrations must be backward compatible for one release (expand → migrate → contract).
3. **Security pass** — OWASP API Top 10 walk-through (ARCHITECTURE §17) with a test or a note per item;
   `/docs` off in prod; security headers checked; dependency audit; a fuzz run of the OpenAPI schema with
   Schemathesis against staging (dev dependency).
4. **Load test** — k6 or Locust script: 200 phones syncing a 40-set workout + catalogue reads; targets in
   ARCHITECTURE §19; results pasted.
5. **Backups** — managed DB daily automated backups with point-in-time recovery (7–14 days, D-9) + a weekly
   encrypted `pg_dump` to a separate bucket (30 days); object storage versioning on the private bucket with
   30-day expiry of old versions (so deletions finish within 30 days, stated in the privacy notice); **a restore
   drill** into staging, then the `deletion_log` re-apply, before launch and every quarter.
6. **Observability** — log shipping and retention on the host, metrics dashboard (request rate, p95, errors,
   queue depth, coach tokens), alerts (5xx rate, readiness failing, queue stuck, DB storage 80 %), error tracker if
   D-13 says yes.
7. **Docs** — `README.md` (setup), `docs/DEPLOY.md`, `docs/runbooks/*`, `docs/openapi.json`; update AGENTS.md
   (`backend/` → `workoutiq-backend/`) with your OK.

**Environments.**

| | dev | staging | prod |
|---|---|---|---|
| Runs | your machine, compose | host from D-1, small sizes | host from D-1 |
| Data | seed + `--with-demo` | seed + test accounts, never real people | real people |
| Deploy | `make dev` | auto on merge to `main` | manual approval of a tag |
| Third parties | fakes | sandboxes (Play test track, App Store sandbox, test email, AI with low budget) | live |
| Secrets | `.env` (git-ignored) | host secret manager | host secret manager |

**Deployment options (your decision, D-1).**

| Option | What | Good | Watch out |
|---|---|---|---|
| **A. AWS Mumbai (ap-south-1) — recommended** | ECS Fargate (api, worker), RDS PostgreSQL 16, ElastiCache (Redis-compatible), S3 + CloudFront, Secrets Manager, ALB + ACM, set up with Terraform/OpenTofu | data stays in India; every piece managed; backups/PITR built in; scales with no redesign | more set-up; AWS bills need watching (budgets + alerts) |
| B. One VM in an India region + managed Postgres | Docker Compose (api, worker, Caddy for TLS) on one VM; managed Postgres; S3-compatible storage | cheapest, simplest to understand | you patch the VM; one machine = downtime on restart; scale later means moving |
| C. Another cloud's India region (GCP asia-south1 / Azure Central India / DigitalOcean Bangalore) | the same pieces as A with their managed services | similar to A | confirm each piece (managed Redis, S3-compatible storage, Postgres 16) exists in that region before choosing |

**Done when.**
```bash
make check                                            # green
gh workflow run ci.yml && gh run watch                # CI green on GitHub
curl -s https://<staging-host>/readyz                 # ok
# restore drill log + load test summary pasted
```

**Unlocks.** Flutter: a staging base URL in a debug build and the production URL in release builds; HTTPS only
(pending.md #17). Admin: deployable with the real API origin in its CSP.

---

## Per-phase checklist (every phase)

1. Migration written and reviewed (`alembic upgrade head` then `alembic downgrade -1` then `upgrade head` again).
2. Tests: unit + integration + the phase's contract tests; `make check` green; real output pasted in the phase
   report.
3. No secret in any file (`git diff` + gitleaks).
4. API.md / DATA_MODEL.md updated if anything changed.
5. Flutter/admin follow-ups written as briefs for flutter-engineer / admin-web-engineer; new phone packages
   (`dio`, `flutter_secure_storage`, `in_app_purchase`) only after your OK.
6. Nothing committed or pushed unless you ask (CLAUDE.md).
