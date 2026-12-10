# workoutIQ backend: system design and architecture

Status: **plan, not built.** Nothing in this folder runs yet. Date: 2026-12-10.

Companion docs: [DATA_MODEL.md](DATA_MODEL.md) (tables), [API.md](API.md) (endpoints), [BUILD_PLAN.md](BUILD_PLAN.md)
(phases and setup), [DECISIONS.md](DECISIONS.md) (questions for you). Decisions in this file are marked
**Decided** (made by this plan, can be changed before the build starts) or **Open → D-n** (needs your answer, see
DECISIONS.md).

Sources are cited as: (spec §n) = `FITZONE_Complete_Master_Prompt.md`, (activity spec §n) =
`WorkoutIQ_Physical_Activity_Specification.md`, (gym guide §n) = `automatic_gym_tracking_flutter_fastapi.md`,
(PLAN.md backend contract) = `fitzone-design/PLAN.md` milestone 6, (sync_privacy.json) = `fitzone-design/data/sync_privacy.json`.

---

## 1. What the backend is for, in plain words

Today the phone app keeps everything on the phone and the admin app runs on sample data in the browser. The backend
is the one server both apps talk to. It:

1. holds **accounts** (sign up, sign in, roles) and keeps them safe;
2. serves the **catalogue** (muscles, exercises, mappings, programs, foods, 3D model versions) that today ships inside
   the apps, seeded from `fitzone-design/data/*.json`;
3. receives the **phone's saved workouts** when the phone is online (the phone stays the first place a workout is
   saved, PLAN.md milestone 6 "Offline first");
4. stores the **personal records** the privacy page says are "Saved to your account" (profile, workouts and sets,
   imports, logs, coach chats, settings; sync_privacy.json `storage.groups.account`);
5. runs the **AI coach** with the AI key kept on the server (spec §14);
6. checks **store purchases** for Premium (spec §26);
7. gives the **admin app** a real, role-checked API for its 27 screens (spec §21);
8. lets each person **export** and **delete** their data (spec §20, §27; DPDP).

Things the backend never receives: camera frames, raw motion samples, location, Bluetooth device addresses
(sync_privacy.json `storage.groups.never_collected`, `used_then_dropped`; activity spec §10).

---

## 2. Context diagram

```
                 ┌───────────────────────┐            ┌────────────────────────┐
                 │  workoutIQ phone app  │            │  workoutIQ admin (web) │
                 │  Flutter, get_storage │            │  Next.js + React + TS  │
                 │  local-first          │            │  staff only            │
                 └──────────┬────────────┘            └───────────┬────────────┘
                 HTTPS, Bearer JWT                     HTTPS, httpOnly cookies + CSRF header
                            │                                     │
                            ▼                                     ▼
                 ┌─────────────────────────────────────────────────────────────┐
                 │                 workoutIQ API (FastAPI, /api/v1)            │
                 └───┬───────────┬──────────────┬──────────────┬───────────┬───┘
                     │           │              │              │           │
              Postgres 16    Redis 7      Object storage   AI provider  Store APIs
              (all records)  (cache,      (S3-compatible;  (server-side (Google Play
                             rate limits, media, GLB,      key only)    Developer API,
                             idempotency, photos, exports)              App Store
                             job queue)                                 Server API)
                                                                         + Email sender
                                                                         + Push (FCM/APNs)
   Health Connect / HealthKit are read ON THE PHONE only. The server never talks to them (activity spec §7).
```

## 3. Container diagram

```mermaid
flowchart LR
  subgraph Clients
    M[Phone app<br/>Flutter]
    A[Admin app<br/>Next.js]
  end
  subgraph Server["workoutIQ backend (Docker images)"]
    API[api<br/>FastAPI + Uvicorn<br/>stateless, N replicas]
    W[worker<br/>arq<br/>background jobs + cron]
  end
  PG[(PostgreSQL 16)]
  R[(Redis 7)]
  S3[(Object storage<br/>MinIO locally, S3 in prod)]
  CDN[CDN<br/>public catalogue media]
  AI[AI provider<br/>D-2]
  ST[Google Play / App Store<br/>server APIs + webhooks]
  EM[Email sender<br/>D-5]
  PU[FCM / APNs<br/>D-3]

  M -->|/api/v1| API
  A -->|/api/v1/admin| API
  API --> PG
  API --> R
  API -->|presigned URLs| S3
  W --> PG
  W --> R
  W --> S3
  W --> EM
  W --> PU
  API -->|stream| AI
  ST -->|webhooks| API
  API --> ST
  S3 --> CDN
  M -->|GET media| CDN
  M -->|PUT upload, presigned| S3
  A -->|PUT upload, presigned| S3
```

| Container | What it is | Scales by |
|---|---|---|
| `api` | FastAPI app under Uvicorn (one Docker image). Stateless: no session in memory. | More replicas behind the load balancer |
| `worker` | Same image, started as `arq app.worker.main.WorkerSettings`. Runs jobs and cron. | More worker processes |
| `postgres` | One PostgreSQL 16 database, `workoutiq`. | Bigger instance; read replica later if needed |
| `redis` | Redis 7. Cache, rate-limit counters, idempotency replay, arq queue. Nothing here is the only copy of anything. | Bigger instance |
| object storage | S3 API. Buckets: `wiq-public` (published catalogue media, GLB, via CDN), `wiq-private` (progress photos, profile photos, data exports, upload staging). | Managed |

**Decided:** one code base, two process types (api, worker). No microservices: one developer, one product.

---

## 4. Code layout (spec §23)

The spec's layout is kept exactly. The top folder is `workoutiq-backend/` (not `backend/`) to match
`workoutiq-mobile/` and `workoutiq-admin/`; AGENTS.md still says `backend/` and should be updated when the build
starts. Additions to the spec layout are marked **(+)**.

```
workoutiq-backend/
  app/
    api/
      v1/
        auth.py            register, login, refresh, logout, verify email, reset password, Google/Apple
        users.py           /me, profile, goals, settings, consents
        muscles.py         muscles + muscle groups (read)
        anatomy.py         published 3D model versions + manifests (read)
        exercises.py       exercises, search, filters, favourites
        equipment.py       equipment + workout categories (read)
        workouts.py        Flutter sync contract: PUT/DELETE workouts, sets; history reads
        nutrition.py       foods, meal plans, food log, water log
        measurements.py    body measurements (weight + tape), progress photos
        recovery.py        recovery estimate
        ai_coach.py        coach chat (SSE streaming), conversations
        notifications.py   notification prefs, push device tokens, in-app notifications
        subscriptions.py   plans, status, verify purchase, restore, store webhooks
        admin.py           admin router: mounts the admin_* routers below
        programs.py   (+)  programs (catalogue) + the person's custom routines + active program
        progress.py   (+)  progress summaries, personal records
        imports.py    (+)  imported workouts from Health Connect / HealthKit
        heart_rate.py (+)  heart-rate summaries (Flutter contract)
        activity.py   (+)  activity spec §7 endpoints, health connections
        privacy.py    (+)  data export, deletions (DPDP), account deletion
        meta.py       (+)  app config for the phone, catalogue version
        admin_*.py    (+)  admin areas split by file (users, catalogue, anatomy, media, content, ops)
      deps.py         (+)  shared dependencies: db session, current user, require_role, require_premium
    core/
      config.py            Settings (pydantic-settings, env vars only)
      security.py          Argon2, JWT, token hashing
      permissions.py       roles, the RBAC matrix (from admin_demo.json roles.matrix), ownership checks
      logging.py           structlog JSON + redaction
      errors.py       (+)  AppError classes + the one error format
      i18n.py         (+)  Accept-Language → en / hi, overlay picking
    models/                SQLAlchemy 2 ORM models, one file per area (auth.py, catalogue.py, workouts.py, …)
    schemas/               Pydantic v2 request/response models, one file per area
    repositories/          DB access only (queries); no business rules
    services/              business rules; call repositories and clients; own the transaction
    clients/          (+)  outside systems behind small interfaces: storage.py, ai.py, email.py, push.py,
                           play_billing.py, app_store.py, google_id.py, apple_id.py
    db/
      base.py              DeclarativeBase, naming convention, UUID/timestamp mixins
      session.py           async engine + session factory
    middleware/
      request_id.py        X-Request-ID in/out, bound to logs
      access_log.py        one structured line per request (no bodies)
      security_headers.py  HSTS, nosniff, frame-deny, CSP for JSON
      maintenance.py  (+)  reads app_config (no blocking; just headers) — see §15
    seed/             (+)  loader for fitzone-design/data/*.json (see DATA_MODEL.md §17)
    worker/           (+)  arq WorkerSettings, jobs/, cron
    main.py                create_app(): routers, middleware, exception handlers, lifespan
  alembic/                 migrations (every schema change)
  tests/                   unit/, integration/, contract/ (Flutter payload fixtures), admin/
  docker/             (+)  Dockerfile, docker-compose.yml, compose.test.yml
  docs/                    these documents
  pyproject.toml, uv.lock, Makefile, .env.example, .pre-commit-config.yaml, alembic.ini, README.md
```

### Layer rules

| Layer | May call | Must not |
|---|---|---|
| `api/v1/*.py` (routers) | `services`, `schemas`, `deps` | touch the DB session directly, hold business rules |
| `services/` | `repositories`, `clients`, other services | build HTTP responses, read `Request` |
| `repositories/` | SQLAlchemy session | commit (the service owns the transaction), call clients |
| `clients/` | the outside world | touch the DB |
| `models/` / `schemas/` | nothing | contain logic beyond validation |

Dependency injection is FastAPI `Depends`: `get_db()` yields one `AsyncSession` per request; services are built per
request from it (`Depends(WorkoutService.dep)`). Tests override `get_db` and the `clients` (fake AI, fake store,
fake email, in-memory storage).

---

## 5. Request lifecycle

```
client
  │  HTTPS (TLS ends at the load balancer)
  ▼
Uvicorn → middleware (outer → inner):
  1. request_id        take X-Request-ID if it is a UUID, else make one; bind to log context
  2. security_headers
  3. CORS              admin origin only (credentials allowed); the phone needs no CORS
  4. access_log        method, route template, status, duration, user_id (hashed), request_id. No bodies, no tokens.
  ▼
router (path + Pydantic validation of params and body → 422 on failure)
  ▼
dependencies:
  current_user   → Bearer header (phone) or cookie + X-CSRF-Token (admin); 401 if missing/expired
  require_role   → 403 forbidden (admin endpoints, matrix check)
  rate_limit     → Redis counter; 429 + Retry-After
  idempotency    → write endpoints with Idempotency-Key (see §8)
  ▼
service → repositories (one transaction: BEGIN … COMMIT; rollback on any error)
  ▼
response model (Pydantic) → JSON (orjson)
  ▼
exception handlers turn AppError / HTTPException / ValidationError / anything else into the one error format (§12)
```

---

## 6. Authentication and roles

### 6.1 Accounts

- Email + password (spec §27). Passwords hashed with **Argon2id** (`argon2-cffi`, RFC 9106 low-memory profile:
  time cost 3, memory 64 MiB, parallelism 4). On login, if the stored hash used older parameters it is re-hashed.
- Password rule matches the app: 8+ characters (PLAN.md v0.4 Register). Also rejected: the 10,000 most common
  passwords (a bundled list, no network call).
- Email verified with a **6-digit code** sent by email (the prototype's verify step, `demo.json demo_auth.verify_code`
  is the mock of it). Reset password by code too (D-6: code taken as the default in phase 1; links if you prefer).
- **Google and Apple sign-in** (the Welcome screen has both, `copy_entry.json welcome_google / welcome_apple`): the
  phone gets an ID token from the platform SDK, the server verifies it (Google certs / Apple JWKS, audience =
  our client IDs) and links it in `auth_identities`. Needs your Google Cloud and Apple Developer accounts (D-7).
- 18+ only (pending.md "Decided" 2026-12-06): register requires `date_of_birth` or an "I am 18 or older"
  confirmation; under 18 → 422 `age_under_18`. This keeps us out of DPDP's parental-consent duties.
- **The sign-up is stored on the code screen** (D-21, decided 2026-12-10). Register checks the whole body (so
  the phone gets field errors early) but stores only the email row: no password, profile or consents.
  `POST /auth/verify-email` takes the same fields plus the code; a matched code, in one transaction, writes the
  profile (`full_name`, `date_of_birth`), appends the consent rows timestamped now, sets the password and marks
  the email verified. So whoever holds the inbox gives the password and the consent, and a sign-up made with
  someone else's email (before, after, or after burning their code) leaves nothing on their account (DPDP).
- Verify-email refuses a finished sign-up (422 `code_invalid`): a verified account changes its password only by
  reset. Forgot sends a reset code only to verified accounts, so reset never finishes a sign-up (it would skip
  the profile and the consent).
- Register or resend for an unverified email just sends a fresh code (the send limits and 60 s cool-down apply;
  the earlier code dies).
- An unverified account has no password, so **login answers exactly like a wrong password** (401
  `invalid_credentials`, same timing via the dummy hash, counted toward the pause) and sends nothing. A sign-in
  can't keep a squatter's code alive, and the response doesn't say the account exists. The app continues an
  unfinished sign-up through register again or "resend code".

#### OTP codes (sign-up and password reset; user rule 2026-12-10, `app/services/otp.py`)

| Rule | How |
|---|---|
| Generation | 6 digits from `secrets.randbelow(10**6)`, zero-padded. Never `random`. |
| Storage | Only `HMAC-SHA256(OTP_PEPPER, "purpose:user_id:code")` in `email_codes.code_hmac`. The code is never stored, logged or returned; compared with `hmac.compare_digest`. `OTP_PEPPER` is refused in staging/prod while it is a placeholder. |
| Purpose | Purpose is in the HMAC and the row: a `verify_email` code can't reset a password, and the reverse. |
| Life | 10 minutes (was 15). |
| Single use | `UPDATE … SET used_at WHERE id AND used_at IS NULL AND expires_at > now AND attempts < 5 RETURNING`: of two parallel requests with the right code exactly one wins. |
| One live code | Sending a code marks every unused code of that user and purpose used. Verify checks only the newest. |
| Attempts | 5 tries per code. Each try is claimed **before** the compare: `UPDATE … SET attempts = attempts + 1 WHERE id AND used_at IS NULL AND expires_at > now AND attempts < 5 RETURNING`, committed; no row back → invalid. Row locking makes it the gate: of 10 parallel guesses at most 5 are compared. |
| One answer | Every failure (wrong, expired, used, replaced, out of tries, other purpose, unknown or deleted account) is 422 `code_invalid` (user rule 2026-12-10, "one message"). |
| Send limits (Redis) | 60 s cool-down per email + purpose (was 30 s); 5 sends per email per hour (was 3); 20 per IP per hour. 429 + `Retry-After` only. Keyed on the email, so the answer doesn't depend on whether an account exists. |
| Check limits (Redis) | verify-email and password/reset: 20 per IP per hour, 10 per email per hour and 30 per email per day (every check counts, right or wrong). |
| No enumeration | register, resend, forgot, verify-email and password/reset take at least 0.3 s (`NO_HINT_MIN_RESPONSE_S`); the first three always answer the same 202. |
| After reset | Every session ends at once (§6.2); the email counts as verified. A successful verify sets `email_verified_at` once. |
| Email | Dev: the console client prints the code (worker stdout) and refuses any `ENV` but `dev`; staging/prod refuse `EMAIL_PROVIDER=console` (D-5). Tests read a fake outbox. Jobs carry the address and code, so they're enqueued with `_expires` = the code's life and kept 0 s after running; the worker sets the `arq` logger to WARNING (arq logs job arguments at INFO). |
| Logs | Events `otp_sent`, `otp_verified`, `otp_failed`, `otp_locked`, `otp_refused` (no try left / not live) with purpose, salted user hash and request id; never the code or the email. |

### 6.2 Tokens

| Token | Form | Life | Where kept |
|---|---|---|---|
| Access | JWT (HS256, `kid` header so keys can rotate), claims: `iss` (`workoutiq-<env>`), `aud` (`workoutiq-api`), `typ`, `sub` (user UUID), `fam` (family id), `role`, `plan`, `iat`, `exp`, `jti`; all required on decode | 15 min | Phone: memory + secure storage. Admin: httpOnly cookie `__Host-wiq_at` |
| Refresh | JWT with `jti` + `fam` (family id). Its SHA-256 hash is stored in `refresh_tokens`. | 30 days, sliding | Phone: secure storage (Keychain / Keystore). Admin: httpOnly cookie `wiq_rt`, path `/api/v1/auth` |

**Refresh-token rotation** (spec §27): every `POST /v1/auth/refresh` marks the old row used and issues a new pair in
the same family (one row per issued refresh token), in one atomic `UPDATE … RETURNING`.

- **Grace window (user decision 2026-12-10, `REFRESH_GRACE_S` = 15):** two refreshes sent at once with the same
  token are one person, not theft. A token first used less than 15 s ago, whose family isn't revoked, is
  accepted again and gets its own fresh pair in the same family. `used_at` keeps the first use, so retries
  can't stretch the window.
- **Reuse:** a used token presented after the 15 s, or a revoked one, revokes the whole family (theft signal)
  and the person has to sign in again (401 `token_reused`). A revoked family is never accepted, even within
  15 s (e.g. right after logout).

Logout revokes the family of the access token
(its `fam` claim, so the phone needn't send the refresh token). Password change revokes every other family (this
device stays signed in); password reset and account deletion revoke all families. Suspension revokes all families and makes every later call return 403 `account_suspended`.

**Instant sign-out** (user rule 2026-12-10): revoking a family also sets Redis `revoked_fam:{fam}` with a TTL of
the access-token life, on logout, reset, password change, reuse detection and (phase 9) suspension. Every
authenticated request checks it with one `EXISTS`, so the family's access tokens stop working at once instead of
living out their 15 minutes. Logout accepts an expired access token (signature, issuer, audience and type are
still checked; only `exp` is skipped), so signing out never fails because the app sat idle.

**Decided:** HS256 with two active keys (`JWT_KEYS` env var, JSON list of `{kid, secret}`; the **first** signs,
all verify).
Only our API verifies tokens, so an asymmetric key adds setup with no gain today.

### 6.3 Admin sessions

The admin's plan (workoutiq-admin/FEATURES.md "Replacing the mock") asks for **httpOnly cookies** and `GET /me` to
re-check the role. So:

- `POST /v1/auth/admin/login` signs in staff only (role in `user_roles`) and sets `__Host-wiq_at` + `wiq_rt`
  cookies (`Secure`, `HttpOnly`, `SameSite=Strict`) plus a readable `__Host-wiq_csrf` cookie. `__Host-` means
  Secure, path `/`, no Domain, so no subdomain can plant one; `wiq_rt` keeps its path `/api/v1/auth` and so
  can't take the prefix.
- Every write made with the cookie (admin writes, `logout`, and `refresh`, which reads `wiq_rt` when the body has
  no token and answers 204 with new cookies) sends `X-CSRF-Token` equal to `__Host-wiq_csrf` (double-submit,
  compared with `hmac.compare_digest`). Missing/mismatched → 403 `csrf_failed`. `POST /v1/auth/admin/login` returns the admin's `Session`
  `{user_id, email, name, role}`.
- CORS allows only `ADMIN_ORIGIN`, with credentials.

### 6.4 Roles (RBAC)

Roles come from the admin data, not the brief's shorter list: `user` (everyone), and staff roles `admin`,
`content_editor`, `support` (`admin_demo.json roles`, `workoutiq-admin/src/shared/types/data.ts StaffRole`).

- `app/core/permissions.py` reads the matrix `role → area → actions` from `admin_demo.json roles.matrix` **in
  place at startup** (`SEED_DATA_DIR`), so nothing is copied and the admin and the API can't drift (phase 1; this
  replaces the earlier "copy + compare" idea, matching DATA_MODEL §17). Startup fails if the roles aren't exactly
  `admin`, `content_editor`, `support`.
- Every admin endpoint declares `require_perm("exercises", "publish")` etc. The UI hiding a button is not security
  (admin `types.ts` header).
- Extra rules from PLAN.md v0.9 / admin types: staff accounts can't be deleted; you can't suspend yourself;
  user delete needs the typed email; muscles are never deleted (their ids are the 3D contract).

### 6.5 Owner-only access

Every private table has `user_id`. Repositories for private data **require** a `user_id` argument and always add
`WHERE user_id = :me`; there is no "get by id" without the owner. A record that exists but belongs to someone else
returns **404**, not 403 (so ids can't be probed). Tests check this for every private endpoint (spec §30
"Permission tests").

---

## 7. Offline sync with the phone (PLAN.md backend contract)

The phone is the first place a workout is saved; the server is the backup and the cross-device copy.

### 7.1 What the phone sends (from `sync_service.dart` `payload()`)

```json
PUT /api/v1/workouts/7b0c…            Idempotency-Key: 7b0c…   (the workout's client_uuid)
{
  "id": "w_2026_12_08_1",              // the phone's local id (kept, shown in export)
  "client_uuid": "7b0c…",
  "routine_id": "ul_upper_a",          // or a custom routine id, or null
  "name": "Upper A",
  "started_at": "2026-12-08T18:30:00+05:30",
  "duration_s": 3840,
  "notes": null,
  "exercises": [
    { "exercise_id": "flat_bench_press",
      "sets": [ { "client_uuid": "…", "kg": 62.5, "reps": 8, "done": true, "method": "manual",
                  "confidence": null, "corrected": false, "auto_reps": null } ] }
  ]
}
```

Then `PUT /api/v1/workouts/{client_uuid}/sets` with the same sets as a flat list, each with `exercise_id` added.
Heart rate goes separately (`PUT /v1/heart-rate/{kind}/{id}`) and only when "Save heart rate to your account" is on.

### 7.2 Server rules

| Rule | How |
|---|---|
| No duplicates | `user_workouts` has `UNIQUE (user_id, client_uuid)`; `workout_sets` has `UNIQUE (user_workout_id, client_uuid)`. `PUT` is create-or-replace on those keys inside one transaction. |
| Same request twice | Returns the same record (200) — never a second copy (sync_privacy.json `idempotency.rule`). |
| Edits | An edited workout is sent again with the **same** client_uuid (sync_privacy.json `edit_rule`). PUT replaces the workout and reconciles sets by set client_uuid (update, insert, delete missing). |
| Conflicts | **Last write received wins** for the person's own workouts (sync_privacy.json `conflict.rule` "last edit on this phone wins"). Two phones on one account: **Open → D-10**. |
| Ownership | The path's client_uuid is looked up only within the caller's `user_id`. Another user's identical UUID is a different row (unique is per user). |
| Validation | Bounds in API.md §4.3 (reps, kg, confidence 0–1, `auto_reps`, duration > 0 so "end after start", catalogue exercise ids). Fails → 422 with field paths. |
| Deletes are idempotent | `DELETE /v1/workouts/{client_uuid}` returns 204 even when it is already gone, so a retried deletion never fails. |
| Sample data | Demo/sample workouts must never be uploaded. The payload has no `sample_data` flag, so the phone has to filter them out (Flutter check in BUILD_PLAN phase 3). |

### 7.3 Status codes the phone must handle (unchanged)

`2xx` ok · no connection → offline · `5xx` / `429` → retry with backoff · `401` → signed out · `422` → invalid
(PLAN.md backend contract). The server keeps sync endpoints to these codes. Two new codes the Flutter `SyncApi`
must map: **`403 account_suspended`** → treat as signed out (no retry), and **`413 payload_too_large`** → treat as
invalid. The full list of contract changes (these two, plus the new imported-workout upload and heart-rate switch
endpoints, and PUT instead of "PATCH" for edits) is API.md §4.6.

### 7.4 Path prefix

The spec fixes the prefix at `/api/v1` (spec §23). The Flutter comments write `/v1/workouts/…`. These agree when
the phone's base URL is `https://<host>/api`. **No contract change.**

---

## 8. Idempotency

Two layers, because the PUT endpoints are also used for edits:

1. **The database is the truth.** Sync PUTs are naturally idempotent: their identity is in the path
   (`client_uuid`, `{kind}/{id}`), backed by unique constraints. A retry can never make a copy, even if Redis is
   empty.
2. **Redis replay cache** for every write that carries `Idempotency-Key`:
   - key `idem:{user_id}:{method}:{route}:{Idempotency-Key}` → `{body_sha256, status, response_body}`, TTL 24 h.
   - Same key + same body hash → the stored response is returned (no DB work).
   - Same key + different body:
     - on **PUT** sync endpoints this is a normal edit (same client_uuid, new content) → processed, cache replaced;
     - on **POST** endpoints → `422 idempotency_key_reused`.
   - While the first request is still running, a second one with the same key waits up to 5 s on a Redis lock,
     then gets `429` with `Retry-After: 1` (the phone retries).
3. `POST` endpoints that create records (food log, coach message, purchase verify, report) **require** the header;
   `PUT`/`DELETE` accept it and use it only for replay. The Flutter contract sends it on every write; that is fine.
4. DELETE deletions use the deletion's own id as the key (`SyncDeletion.id` in `sync_api.dart`).

A DB table `idempotency_keys` is **not** needed for correctness (layer 1 covers it); it is listed in DATA_MODEL.md
only as an optional audit if Redis loss ever matters for POSTs.

---

## 9. Rate limiting

Redis sliding-window counters (one small Lua script in `app/services/rate_limit.py`, no extra library; refused
hits aren't counted, so waiting `Retry-After` always works). Key = user id when signed in,
else client IP (uvicorn `--proxy-headers` with `--forwarded-allow-ips` set to our load balancer only). Phase 1
keeps the limits as constants next to the code that applies them; they move to env settings if a deploy ever
needs different numbers. Starting values:

| Group | Limit |
|---|---|
| `POST /auth/login`, `/auth/admin/login` | 5 / min per IP+email; 20 / hour per IP. Pauses (user rule 2026-12-10, "email + network"): 10 failures for one IP+email in 1 h → 15-min pause for that IP+email; 50 failures for one email from anywhere in 1 h → 15-min pause for the email. Each further failure while the window is full restarts the pause, so continued guessing extends it. A pause still answers 401 `invalid_credentials` (no hint). Failures are counted with the same Lua script (atomic), so a pause can't be skipped by racing. Wrong current passwords on `/auth/password/change` count as failures. |
| `POST /auth/password/change` | 5 / min per user |
| `POST /auth/register`, `/auth/password/forgot` | 5 / hour per IP, plus the code send limits in §6.1 "OTP codes" (60 s cool-down per email + purpose, 5 / hour per email, 20 / hour per IP) |
| `POST /auth/verify-email`, `/auth/password/reset` | 20 / hour per IP, 10 / hour and 30 / day per email (phase 1: 5 / hour per IP would lock out a whole mobile-carrier NAT after a few typos; each code also dies after 5 wrong tries) |
| Sync writes (workouts, sets, heart rate, imports, activity) | 120 / min per user (a big backlog after a long offline trip still fits) |
| Coach | 10 / min per user + daily cap (D-2) |
| Other reads | 300 / min per user |
| Admin | 120 / min per staff member; uploads 20 / hour |

Response: `429` with `Retry-After` and error code `rate_limited`. The phone treats 429 as "retry later" (contract).

---

## 10. Background jobs

**Decided: arq.** Reasons:

- It is **async** and runs the same async SQLAlchemy code as the API (Celery is sync-first; RQ is sync only).
- It uses **Redis**, which we already run (spec §2); no RabbitMQ.
- It is small (one process type, cron built in) — right size for one developer.
- Trade-off: smaller community than Celery, no built-in canvas/chords. We don't need them. Jobs are written to be
  idempotent so a retry is safe.

Jobs:

| Job | Trigger |
|---|---|
| `send_email` (verify code, reset, export ready) | enqueue |
| `process_upload` (check type by magic bytes, image size / strip EXIF / re-encode, video length via `ffprobe`, GLB mesh-name list, then mark ready) | after upload "complete" |
| `refresh_progress_records` (PRs) and `refresh_recovery_cache` for one user | after a workout PUT/DELETE |
| `build_data_export` (JSON + photos zip to private bucket, link valid 24 h) | `POST /v1/me/export` |
| `purge_account` (hard delete rows + objects) | account deletion, then a daily sweep |
| `purge_expired` (refresh tokens, email codes, staging uploads, old exports, idempotency rows) | cron, nightly |
| `send_push` | schedule / event (phase 7, only if D-3 says so) |
| `reconcile_subscriptions` (re-check entitlements near expiry) | cron, hourly |
| `aggregate_activity_daily` | after `POST /v1/activity/sync` |
| `refresh_admin_dashboard` (KPIs) | cron, every 15 min |

---

## 11. Files and media (spec §2 "S3-compatible", §27 "secure file upload", "private media access")

- **Local:** an S3-compatible store, chosen in the first phase that stores files (the MinIO image is gone; see
  DECISIONS D-12). **Prod:** S3 or any
  S3-compatible store in the chosen region (D-1).
- **Uploads never pass through the API.** The flow:
  1. client asks to upload (`POST …/uploads` with name, type, size) → server checks against limits
     (admin `upload_limits`, D-14), creates a `media_uploads` row (`pending`) and returns a **presigned PUT URL**
     (5 min, exact content-type and content-length bound) to the `staging/` prefix of `wiq-private`;
  2. client PUTs the file (the admin shows progress);
  3. client calls `…/uploads/{id}/complete` → the `process_upload` job checks the real bytes (magic number, not the
     file name), size, pixels / length, and for GLB the mesh names; on success it moves the object to its final key
     and marks the row `ready`; on failure `failed` with a reason key (the admin's `onChecking` state).
- **Public** objects (published exercise images/videos, published GLB): `wiq-public`, served via CDN with long cache
  headers and content-hashed keys (spec §28 "CDN delivery", "asset caching").
- **Private** objects (progress photos, profile photos, exports): `wiq-private`, never public; read through
  **short presigned GET URLs** (5 min) issued only to the owner (spec §18 "private progress photos").
- Images are re-encoded (WebP, max 2048 px, EXIF/GPS stripped) and get a thumbnail (spec §28 "image compression").
  Pillow in the worker.
- Antivirus scanning: not planned for images/video/GLB that are re-encoded or parsed; noted as an option in D-14.

---

## 12. Error format (one for both apps)

Every non-2xx response:

```json
{
  "error": {
    "code": "validation_failed",
    "message_key": "errors.validation_failed",
    "params": {},
    "fields": {
      "exercises[0].sets[2].reps": { "key": "errors.reps_range", "params": { "min": 0, "max": 3600 } }
    },
    "details": {},
    "request_id": "6f1c0f3e-…"
  }
}
```

- `code`: stable machine code (`unauthenticated`, `token_expired`, `account_suspended`, `forbidden`,
  `csrf_failed`, `not_found`, `conflict`, `validation_failed`, `idempotency_key_reused`, `rate_limited`,
  `payload_too_large`, `premium_required`, `coach_disabled`, `coach_quota_reached`, `server_error`).
- Codes and field keys are the enums in `app/core/messages.py` (`ErrorCode`, `FieldError`), each with its status
  and master English wording; `AppError(ErrorCode.X)` takes its status from there. `make messages` writes
  `docs/messages.md` for content-curator; `tests/unit/test_messages.py` fails on an unused member, a code written
  as a string, or a mismatch with API.md §2.
- `message_key` and `fields[].key` are **copy keys**, never display text. The admin already renders copy keys
  (`workoutiq-admin/src/shared/lib/api/errors.ts`: `fields` = `{ path: { key, params } }`). The keys the server
  can return are listed in API.md §2 and must be added to `fitzone-design/data/copy_*.json` by content-curator
  (handoff, BUILD_PLAN phase 1).
- `409 conflict` carries `details` (e.g. which programs block an exercise delete) — the admin's delete dialogs list
  them (PLAN.md v0.9 "Locked deletes").
- 5xx never includes stack traces or SQL. The request id ties it to the log line, which has the error type and
  the stack but not the exception message (a database error's DETAIL can hold row values). A 500 still gets
  the security headers and `Cache-Control: no-store`.

Status codes: 400 malformed JSON · 401 · 403 · 404 · 405 · 409 · 413 · 415 · 422 · 429 · 500 · 503.

---

## 13. Observability

- **Logs:** `structlog`, JSON to stdout, one line per request + one per job. Fields: `ts`, `level`, `event`,
  `request_id`, `route`, `status`, `duration_ms`, `user` (salted hash of the user id), `app_version` (header
  `X-App-Version`), `attempt` for sync.
- **Never logged** (sync_privacy.json `logging.never`, gym guide §12): access/refresh tokens, passwords, codes,
  health data, heart rate, GPS/location, request or response bodies of private endpoints, email addresses
  (only hashed). A redaction processor drops known keys; a test posts a workout + heart rate and asserts none of
  the values appear in captured logs.
- **Request ids:** `X-Request-ID` echoed on every response and inside every error body.
- **Health:** `GET /healthz` (process is up, no deps) and `GET /readyz` (DB `SELECT 1`, Redis `PING`, migrations at
  head). Both outside `/api/v1`, not rate-limited, no auth, no details in the body beyond ok/fail per dependency.
- **Metrics:** Prometheus at `GET /metrics` on an internal port only: request count/latency by route template and
  status, DB pool use, Redis latency, arq queue depth and job failures, coach tokens used, sync outcomes by code.
- **Errors:** an error tracker (Sentry or similar) is optional, **Open → D-13**; if used, request bodies and
  headers are scrubbed before sending.

---

## 14. Versioning, pagination, search, i18n

- **Versioning:** everything under `/api/v1` (spec §23). Additive changes (new fields, new endpoints) stay in v1.
  A breaking change gets `/api/v2` for that router only, and v1 stays for at least two app releases. Clients
  must ignore unknown fields.
- **Pagination:** cursor-based for growing personal lists (history, meals, measurements, coach messages, audit):
  `?limit=50&cursor=<opaque>` → `{ "items": [...], "next_cursor": "…" | null }`. Keyset on
  `(started_at DESC, id DESC)` etc., so pages stay stable while new workouts arrive. Admin tables and catalogue use
  the same envelope with `limit` up to 500 (the admin loads its small tables in one call) and add `total`.
- **Search and filtering** (spec §10): exercises by `q` (name, Postgres `pg_trgm` similarity + `ILIKE`),
  `muscle`, `group`, `equipment`, `difficulty`, `category`, `type`; foods by `q`, `diet`, `category`.
- **i18n (en / hi):** catalogue text is returned in the language from `Accept-Language` (`hi`, `hi-IN` → Hindi;
  anything else → English). Hindi comes from the overlays `fitzone-design/data/i18n/hi_IN/*.json`, stored in an
  `i18n` JSONB column per catalogue row; a missing Hindi field falls back to English. App UI copy is **not**
  served by the API (it stays in the apps). Error and message texts are copy keys, so they need no server
  translation. The admin stays English (`i18n/README.md`). The Hindi overlays are machine-written and unreviewed
  (pending.md "Content & copy") — the API passes that on as `"i18n_reviewed": false` in `/v1/meta/catalog`.

---

## 15. App config and maintenance

`app_config` (admin Config screen: `coach_enabled`, `form_check_enabled`, `maintenance_message`,
`min_app_version`) is served to the phone by `GET /v1/meta/app-config` (no auth, cached 60 s). The phone decides
what to show. The server itself enforces only `coach_enabled` (coach endpoints return 503 `coach_disabled`).
There is no server-side "maintenance mode" that blocks requests — not asked for by the sources.

---

## 16. AI coach proxy (spec §14, `coach.json`)

```
phone ──POST /v1/ai-coach/chat (SSE)──▶ api
                                         1. auth, premium check (coach.json access = "premium"), coach_enabled
                                         2. rate + daily quota (Redis counter, per user per day)
                                         3. red-flag patterns (coach.json red_flag) → fixed reply, no model call
                                         4. safety patterns (coach.json safety)     → fixed reply, no model call
                                         5. build context: ONLY experience, equipment, goal, active program name,
                                            last 4 weeks' workout counts per muscle group (no notes, no heart rate,
                                            no body measurements, no name, no email)
                                         6. stream from provider (D-2) with system prompt: fitness only, no diagnosis,
                                            no injury treatment, estimates labelled, refer to a professional
                                         7. save user + assistant messages, tokens used
  ◀── text/event-stream: event: delta {text} … event: done {message_id, tokens}
```

- The **API key** lives only in the server env (`AI_API_KEY`); never in the app, never logged (spec §14, §27).
- **Cost limits:** per-user daily message cap and max output tokens per answer (config), plus a **global monthly
  budget** counter; when it is reached the coach returns `503 coach_quota_reached` (the app shows its "coach is
  unavailable" state). Numbers are **Open → D-2**.
- The red-flag and safety regexes are read from `coach.json` at seed/startup (not copied into Python), and the
  existing `fitzone-design/tools/check_coach.py` test cases are reused as server tests.
- Hindi: the reply language follows `Accept-Language`.
- Activity summaries as coach context come later (activity spec §9; pending.md #6) and only if the person turned
  activity sync on.
- Users can report a coach answer (admin report type `coach_answer`); the report stores the message id, not a copy
  of the chat.

---

## 17. Security (spec §27, OWASP API Top 10)

| Risk / requirement | Control |
|---|---|
| Broken object-level auth (API1) | Owner filter in every private repository; 404 for others' ids; tests per endpoint |
| Broken auth (API2) | Argon2id, short access JWT, refresh rotation + reuse detection, login rate limits, no account-exists hints |
| Broken property-level auth (API3) | Separate request schemas (no `user_id`, `role`, `plan` accepted from clients); response schemas whitelist fields (the export whitelist idea from sync_privacy.json) |
| Resource consumption (API4) | Rate limits, body size limit (1 MB JSON → 413 `payload_too_large`: `middleware/body_limit.py` for a declared Content-Length, FastAPI's router `max_body_size` for chunked bodies; 5 MB for a sync batch in phase 3), list `limit` caps, coach quotas, upload size bound in presigned URL |
| Function-level auth (API5) | `require_perm(area, action)` on every admin route; a test walks all routes and fails if an `/admin` route lacks it |
| Sensitive business flows (API6) | Purchases verified with the store server-side only (spec §26 "do not simulate successful payments") |
| SSRF (API7) | The server never fetches client-supplied URLs; uploads go to presigned S3 keys we choose |
| Misconfiguration (API8) | Security headers, CORS allow-list, debug off, docs (`/docs`, `/openapi.json`) on in dev only, non-root container |
| Inventory (API9) | One OpenAPI file generated in CI and committed to `docs/openapi.json` (phase 11) |
| Unsafe consumption (API10) | Store webhooks verified (Google Pub/Sub OIDC token; Apple signed JWS chain) |
| Input validation | Pydantic v2 strict models, bounds, enums; SQL only via SQLAlchemy parameters |
| Secrets | Env vars only; `.env.example` in git with placeholders; real `.env` blocked by the repo's guard hook; prod secrets in the host's secret manager (D-1) |
| Audit logging | `audit_logs` for every staff write and for sensitive user actions (login from a new device is **not** tracked — not asked for) |
| Secure account deletion | §18 below |
| Transport | HTTPS only, HSTS; TLS at the load balancer; DB and Redis on a private network with TLS where the host offers it |
| At rest | Managed DB/storage encryption at rest; private bucket; field-level encryption **Open → D-15** |

---

## 18. Privacy and data rights (DPDP Act 2023, activity spec §10)

What the plan provides (the legal text itself needs a lawyer; pending.md #18):

| Right / duty | How |
|---|---|
| Notice and consent | `user_consents` stores which privacy-notice version was accepted and when (register checkbox, PLAN.md v0.4); health-data imports have their own opt-in recorded on the phone and, when synced, as `connected_health_sources.granted_types` |
| Access / export | `POST /v1/me/export` builds the same whitelisted JSON the phone exports (sync_privacy.json `export_whitelist`, `export_fields`), plus server-only items (coach chats, subscription status). Ready link by email + in-app, 24 h |
| Correction | Profile/goals/settings editable via `/v1/me/*` |
| Erasure | Scoped deletes from the contract (one workout, counting data, imported workouts, heart rate) + activity imported data + account deletion |
| Withdraw consent | Heart-rate switch off → `DELETE /v1/me/heart-rate`; disconnect a health source → `DELETE /v1/health-connections/{id}` (activity spec §7, §10.6–7) |
| Grievance contact | Served in `GET /v1/meta/app-config` as `grievance_contact` (D-11) |
| Breach handling | Runbook in phase 11 (who to notify, within what time) — needs legal confirmation |
| Children | 18+ only, so no parental consent flow |
| No selling / ads | No health data leaves to third parties except the AI provider for coach messages the person sends (stated in the notice) |
| Data location | India region recommended (D-1) |

**Account deletion:** `DELETE /v1/me` (password or fresh sign-in required, typed confirmation in the app) →
immediately: status `deleted`, all tokens revoked, login blocked, store subscription left for the person to cancel in
the store (we can't cancel it for them; the app says so). Then `purge_account` hard-deletes every row with that
`user_id` and every object under `users/{user_id}/` within 24 h. Kept: `audit_logs` rows that mention the user id
(no personal data in them) and a `deletion_log` row (user id + date) so a backup restore can re-delete. Backups
age out by their own retention (D-9).

**Health-data handling:** heart-rate summaries are stored only after the person turns on "Save heart rate to your
account" (default off, sync_privacy.json `hr_sync`). Activity data is stored only for categories the person allowed
and only at the level D-8 decides (daily summaries recommended, activity spec §10.12 "minimise retention").

---

## 19. Performance (spec §28)

| Target (p95, server time) | How |
|---|---|
| Catalogue reads < 50 ms | Redis cache per (endpoint, language, catalogue version); `ETag` + `Cache-Control: max-age=300`; 304s. Version bumps on every admin publish |
| Sync PUT < 150 ms for 40 sets | One transaction, bulk upsert of sets (`INSERT … ON CONFLICT`), PR/recovery refresh moved to the worker |
| History page < 80 ms | Keyset pagination, index `(user_id, started_at DESC)` |
| Admin lists < 200 ms | Indexed filters; dashboard KPIs precomputed by cron |
| Media | Never through the API; CDN with content-hashed keys; images WebP + thumbnails; video served as uploaded (≤100 MB, ≤60 s per admin limits); GLB served compressed (Draco/Meshopt is the 3D pipeline's job, spec §7) |

DB pool: 10 per API replica (asyncpg), `statement_timeout` 5 s for API, 60 s for worker. N+1 avoided with
`selectinload`. A load test (k6 or Locust) in phase 11.

---

## 20. Environments

| | dev | staging | prod |
|---|---|---|---|
| Where | your machine, native Postgres + Redis (D-12 note) | same host type as prod, smaller | D-1 |
| Data | seed + test users | seed + test accounts; never real people | real |
| AI / store / email / push | fakes by default; real sandbox keys optional | sandbox (Play test track, App Store sandbox, test email) | live |
| Docs `/docs`, `/openapi.json` | on | off (phase 1 fix round; `make openapi` builds the file) | off |
| Deploy | `make dev` | auto on merge to `main` | manual approval of a tagged release |

---

## 21. Decisions and open questions in this file

Decided here: FastAPI layout per spec §23 with marked additions · `workoutiq-backend/` folder name · arq · HS256 JWT
with kid rotation · refresh rotation with family reuse detection · cookies + CSRF for admin · owner-only 404 ·
DB-first idempotency + Redis replay · last-write-wins · presigned uploads · one error format with copy keys ·
cursor pagination · Hindi via overlay JSONB · `/api` base URL so the Flutter `/v1/...` paths stay as written.

Open (DECISIONS.md): D-1 hosting/region · D-2 AI provider and limits · D-3 push · D-4 payments · D-5 email ·
D-6 reset by code or link · D-7 Google/Apple accounts · D-8 activity data level · D-9 retention · D-10 two phones ·
D-11 grievance contact · D-12 local object store · D-13 error tracker · D-14 upload limits · D-15 field encryption ·
D-16 heart-rate switch final · D-17 catalogue ids · D-18 user reports from the app · D-19 free vs Premium ·
D-20 code repo and GitHub. (D-21 decided: password set on the code screen.)
