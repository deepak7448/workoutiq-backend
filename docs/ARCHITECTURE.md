# workoutIQ backend: system design and architecture

Status: **phases 0–8 built (phase 8: subscriptions, real store sandbox checks still open); the rest is plan.** Date: 2026-12-11.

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
2. serves the **catalogue** (muscles, exercises, mappings, programs, foods) that today ships inside the apps,
   seeded from `fitzone-design/data/*.json`; the phone takes the body data in one snapshot (`GET /v1/catalog`).
   The **3D body never comes from the server**: the phone and the admin ship it themselves (user decision
   2026-12-12, DECISIONS D-22);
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
                             rate limits, media,           key only)    Developer API,
                             idempotency, photos, exports)              App Store
                             job queue)                                 Server API)
                                                                         + Email sender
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

  M -->|/api/v1| API
  A -->|/api/v1/admin| API
  API --> PG
  API --> R
  API -->|presigned URLs| S3
  W --> PG
  W --> R
  W --> S3
  W --> EM
  API -->|stream| AI
  ST -->|webhooks| API
  API --> ST
  S3 --> CDN
  M -->|GET media| CDN
  M -->|photos, in one request| API
  A -->|videos: PUT, presigned| S3
```

| Container | What it is | Scales by |
|---|---|---|
| `api` | FastAPI app under Uvicorn (one Docker image). Stateless: no session in memory. | More replicas behind the load balancer |
| `worker` | Same image, started as `arq app.worker.main.WorkerSettings`. Runs jobs and cron. | More worker processes |
| `encoder` | The worker image, started as `uvicorn app.encoder:app`: ffprobe/ffmpeg for admin videos, no secrets, no network out (phase 11) | One at a time per task; more tasks |
| `postgres` | One PostgreSQL 16 database, `workoutiq`. | Bigger instance; read replica later if needed |
| `redis` | Redis 7. Cache, rate-limit counters, idempotency replay, arq queue. Nothing here is the only copy of anything. | Bigger instance |
| object storage | S3 API. Buckets: `wiq-public` (published exercise media, via CDN), `wiq-private` (progress photos, profile photos, data exports, upload staging). | Managed |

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
        catalog.py         the catalogue snapshot for the phone (read)
        muscles.py         muscles + muscle groups (read)
        exercises.py       exercises, search, filters, favourites
        equipment.py       equipment + workout categories (read)
        workouts.py        Flutter sync contract: PUT/DELETE workouts, sets; history reads
        nutrition.py       foods, meal plans, food log, water log
        measurements.py    body measurements (weight + tape), progress photos
        recovery.py        recovery estimate
        ai_coach.py        coach chat (SSE streaming), conversations
        notifications.py   notification preferences only (D-3 = A: the phone sends every notification)
        subscriptions.py   plans, status, verify purchase, restore, store webhooks
        admin.py           admin router: mounts the admin_* routers below
        programs.py   (+)  programs (catalogue) + the person's custom routines + active program
        progress.py   (+)  progress summaries, personal records
        imports.py    (+)  imported workouts from Health Connect / HealthKit
        heart_rate.py (+)  heart-rate summaries (Flutter contract)
        activity.py   (+)  activity spec §7 endpoints, health connections
        privacy.py    (+)  data export, deletions (DPDP), account deletion
        meta.py       (+)  app config for the phone, catalogue version
        admin_*.py    (+)  admin areas split by file (users, catalogue, media, content, ops)
      deps.py         (+)  shared dependencies: db session, current user, require_role, require_premium
    core/
      config.py            Settings (pydantic-settings, env vars only)
      security.py          Argon2, JWT, token hashing
      permissions.py       roles, the RBAC matrix (from admin_demo.json roles.matrix), ownership checks
      logging.py           structlog JSON + redaction
      errors.py       (+)  AppError classes + the one error format
    models/                SQLAlchemy 2 ORM models, one file per area (auth.py, catalogue.py, workouts.py, …)
    schemas/               Pydantic v2 request/response models, one file per area
    repositories/          DB access only (queries); no business rules
    services/              business rules; call repositories and clients; own the transaction
    clients/          (+)  outside systems behind small interfaces: storage.py, ai.py, email.py,
                           play_billing.py, app_store.py, google_id.py, apple_id.py
    db/
      base.py              DeclarativeBase, naming convention, UUID/timestamp mixins
      session.py           async engine + session factory
    middleware/
      request_id.py        X-Request-ID in/out, bound to logs
      access_log.py        one structured line per request (no bodies)
      security_headers.py  HSTS, nosniff, frame-deny, CSP for JSON
      trusted_host.py      Host must be in ALLOWED_HOSTS (400), except /healthz and /readyz
      maintenance.py  (+)  reads configuration (no blocking; just headers) — see §15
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
  3. trusted_host      Starlette's TrustedHostMiddleware: a Host outside ALLOWED_HOSTS → plain-text 400 (before
                       the error handlers, so not the §12 body); /healthz and /readyz skip it (ALB health checks
                       send the task's IP)
  4. CORS              admin origin only (credentials allowed; may send If-None-Match, may read ETag); the phone
                       needs no CORS
  5. access_log        method, route template, status, duration, user_id (hashed), request_id. No bodies, no tokens.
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
response model (Pydantic) → JSON (Pydantic's own serializer)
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
- **Google sign-in (built 2026-12-18, Android)**: `services/google_sign_in.py`, `clients/google_id.py`. The server runs
  the OAuth code flow with its own client secret (user: "not use google_sign_in from app use from backend"); the app
  only opens `/v1/auth/google/start` in the browser and gets a one-time code back on `com.workoutiq.app://google`. PKCE
  on both legs: ours with Google, and the app's with us, so another app that claims that link can't use the code. The
  two steps live in Redis for 10 minutes (`google:state:*`, `google:code:*`). A link is by
  Google's `sub`, never the email. The first time, it joins the verified account with the same email, or makes one
  after the age and terms ticks. Only for mailboxes Google runs (`@gmail.com`, or a Workspace `hd` claim): an address
  at another provider may have changed hands since Google checked it. Such an account has no password: deleting it
  takes Google's page again, and password reset sets the first one. Changing the login email removes the links.
- **Google and Apple sign-in, the plan** (the Welcome screen had both, `copy_entry.json welcome_google / welcome_apple`): the
  phone would get an ID token from the platform SDK (Google no longer does, see above), the server verifies it (Google certs / Apple JWKS, audience =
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
| Email | Sent over SMTP (§10.1). Dev: the console client prints the code (worker stdout) and refuses any `ENV` but `dev`; staging/prod refuse `EMAIL_BACKEND=console`. Tests read a fake outbox. Jobs carry the address and code, so they're enqueued with `_expires` = the code's life and kept 0 s after running; the worker sets the `arq` logger to WARNING (arq logs job arguments at INFO). |
| Logs | Events `otp_sent`, `otp_verified`, `otp_failed`, `otp_locked`, `otp_refused` (no try left / not live) with purpose, salted user hash and request id; never the code or the email. |

### 6.2 Tokens

| Token | Form | Life | Where kept |
|---|---|---|---|
| Access | JWT (HS256, `kid` header so keys can rotate), claims: `iss` (`workoutiq-<env>`), `aud` (`workoutiq-api`), `typ`, `sub` (user UUID), `fam` (family id), `role`, `iat`, `exp`, `jti`; all required on decode. No `plan` claim (removed in phase 8: a token would keep Premium for 15 min after a refund; every Premium check reads `subscriptions`) | 15 min | Phone: memory + secure storage. Admin: httpOnly cookie `__Host-wiq_at` |
| Refresh | JWT with `jti` + `fam` (family id). The SHA-256 of its `jti` is stored in the user's one `refresh_tokens` row. | 30 days from a phone sign-in, 7 days from an admin sign-in (admin security review S1, user 2026-12-23); not extended by refresh. No idle limit: an admin sign-in unused for hours still refreshes until its 12 h end (user removed the staff idle sign-out 2026-12-25). A password change checks the sign-in is still live under the sign-in lock, after the password hash (staff session review S1). All lifetimes are bounded at settings load (R5) | Phone: secure storage (Keychain / Keystore). Admin: httpOnly cookie `wiq_rt`, path `/api/v1/auth` |

**One device at a time (user decision 2026-12-10; replaces the earlier one-row-per-refresh-token design).**
Each user has exactly one `refresh_tokens` row, `UNIQUE (user_id)`, **across clients**: signing in on the admin
site signs the phone out and the reverse (confirmed by the user). To allow one phone and one admin session
instead, make the key `(user_id, client)`: one line in the model and migration, plus the lookups by user.

- **Sign-in (any client):** the user's `users` row is locked (`SELECT … FOR NO KEY UPDATE`), so one person's
  sign-ins run one after the other even with no token row yet, or only a revoked one. Then the token row is read
  and replaced in place (`INSERT … ON CONFLICT (user_id) DO UPDATE`): new `family_id`, new `token_hash`, new
  `expires_at`, `revoked_at` NULL. If the old family was still live it goes on the Redis block with the reason
  `replaced`, so the other device's access token stops at once, and the owner gets a **"new sign-in" email**
  (template `new_sign_in`, queued on arq; §10.1): which client and when, no IP
  or location, and "Not you? Reset your password". Two sign-ins racing: the second waits and replaces the first
  (last one wins).
- **Refresh rotation** (spec §27), one atomic `UPDATE … RETURNING` on the row, where `fam` = `family_id` and the
  row is live. The row holds **one hash** (user decision 2026-12-10): the next token's `jti` is derived from the
  presented one (HMAC with the signing key, `next_refresh_jti`), so the replaced token is recognised by its
  successor:
  - hash(token) = `token_hash` → rotate in place: `token_hash` ← hash(next), `rotated_at` ← now;
  - **grace window (`REFRESH_GRACE_S` = 15):** hash(next(token)) = `token_hash` and `rotated_at` is under 15 s
    old → the token the last rotation replaced (two refreshes sent at once, not theft): the same next pair again,
    nothing changes. `rotated_at` only moves on a real rotation, so retries can't stretch the window.
- **Refused refresh:**
  - `fam` ≠ the row's `family_id` → 401 `session_replaced` (a newer sign-in replaced this device; not theft);
  - the row is revoked or expired → 401 `unauthenticated` (`token_expired` when the JWT itself expired);
  - same family but neither rule matches → theft: the row is revoked, the family blocked, 401 `token_reused`.
- Logout revokes the row if it is still the access token's family (`fam` claim, so the phone needn't send the
  refresh token; a replaced device signing out leaves the new one alone). Password reset and account deletion
  revoke the row. **Password change** gives this device a new family and pair (Bearer: 200 `Tokens`; cookies: 204
  with new cookies) and blocks the old family, so a stolen copy of the old tokens stops too. The new family keeps
  the sign-in's client (`cli`), not the transport's; an admin one keeps its original 7-day end (sign-in review R2). Suspension revokes
  the row and makes every later call return 403 `account_suspended`.
- **Redis down while blocking:** the block (and the sign-in email) runs after the database commit; a Redis error
  there is logged (`family_block_failed`, `email_not_queued`) and the request still succeeds. The ended family's
  refresh already fails; only its access tokens live on, for at most their 15 minutes.

**Instant sign-out** (user rule 2026-12-10): ending a sign-in also sets Redis `revoked_fam:{fam}` = `replaced` or
`revoked`, with a TTL of the access-token life, on sign-in elsewhere, logout, reset, reuse detection and (phase 9)
suspension. Every authenticated request reads it with one `GET`, so the family's access tokens stop working at
once instead of living out their 15 minutes; `replaced` answers 401 `session_replaced`, `revoked` 401
`unauthenticated`. Logout accepts an expired access token (signature, issuer, audience and type are still
checked; only `exp` is skipped), so signing out never fails because the app sat idle.

**Decided:** HS256 with two active keys (`JWT_KEYS` env var, JSON list of `{kid, secret}`; the **first** signs,
all verify).
Only our API verifies tokens, so an asymmetric key adds setup with no gain today.

### 6.3 Admin sessions

**Today's design (updated 2026-12-23, admin security review S13).** The admin web app (Next.js) never lets the
browser hold a backend token and never calls the API from the browser:

- Staff sign in with NextAuth on the admin's own server. Its `authorize()` calls `POST /v1/auth/admin/login`
  (staff only: role in `user_roles`), which answers the staff member's `Session` `{user_id, email, name, role, expires_at}`
  and sets `__Host-wiq_at` + `wiq_rt`. The admin server reads the two tokens from those `Set-Cookie` lines and
  keeps them inside NextAuth's encrypted, httpOnly session cookie. The sign-in carries `cli: admin` in the token
  itself.
- The browser calls `/api/v1/…` on the admin's own origin. A server-side forwarder
  (`workoutiq-admin/src/server/apiProxy.ts`) sends each call on to the API with `Authorization: Bearer <access>`,
  refreshes with `POST /v1/auth/refresh` (refresh token in the body) and ends the sign-in with
  `POST /v1/auth/logout` (Bearer, expired access token accepted). So the API sees Bearer calls from one server,
  never browser cookies, and the cookie + `X-CSRF-Token` checks below don't run for the admin.
- CSRF is handled by the forwarder: it refuses any call whose `Sec-Fetch-Site` is present and not `same-origin`,
  and any write whose `Origin` isn't the admin's own. It forwards only `/v1/admin/*` and `GET /v1/me`, one safe
  path segment at a time.
- A staff sign-in ends 7 days after login at most, in the API and in the admin's own session
  (`workoutiq-admin/src/server/auth.ts`). There is no idle sign-out (user decision 2026-12-25). An access token
  never outlives the 7-day end. The admin's NextAuth session ends at the `Session.expires_at` it got (the same as
  the `wiq_rt` cookie's `Max-Age`). "Remember me" was added and then removed by the user (2026-12-26; migration
  `0007` drops its `admin_sign_in` setting). A sign-in ended by theft (`token_reused`) or replacement logs `sign_in_ended` with
  the reason and a hashed user id (no audit row, user decision 2026-12-23).
- **No CORS is needed for the admin**: the browser only talks to the admin's origin. `ADMIN_ORIGIN` (CORS with
  credentials, `app/main.py`) is now unused by the admin; removing it, or keeping it for a future browser client,
  is a backend decision (not made here).

**Still supported by the backend (cookie mode, unused by today's admin).** `POST /v1/auth/admin/login` also sets a
readable `__Host-wiq_csrf` cookie; `__Host-` means Secure, path `/`, no Domain, so no subdomain can plant one, and
`wiq_rt` keeps its path `/api/v1/auth` so can't take the prefix. A call authenticated by the access cookie (not a
Bearer header) must, on writes (admin writes, `logout`, and `refresh`, which reads `wiq_rt` when the body has no
token and answers 204 with new cookies), send `X-CSRF-Token` equal to `__Host-wiq_csrf` (double-submit, compared
with `hmac.compare_digest`). Missing/mismatched → 403 `csrf_failed`.

### 6.4 Roles (RBAC)

Roles come from the admin data, not the brief's shorter list: `user` (everyone), and staff roles `admin`,
`content_editor`, `support` (`admin_demo.json roles`, `workoutiq-admin/src/shared/types/data.ts StaffRole`).

- `app/core/permissions.py` reads the matrix `role → area → actions` from `admin_demo.json roles.matrix` **in
  place at startup** (`SEED_DATA_DIR`), so nothing is copied and the admin and the API can't drift (phase 1; this
  replaces the earlier "copy + compare" idea, matching DATA_MODEL §17). Startup fails if the roles aren't exactly
  `admin`, `content_editor`, `support`.
- Every admin endpoint declares `require_perm("exercises", "publish")` etc. The UI hiding a button is not security
  (admin `types.ts` header).
- **Staff permissions only in an admin-site sign-in** (user decision 2026-12-10). The access token carries the
  sign-in's client (`cli`: `mobile` | `admin`, from `refresh_tokens.client`, kept through refreshes), and
  `require_perm` refuses with 403 `forbidden` unless it is `admin`. A staff account signed in on the phone is an
  ordinary user there; a leaked phone token can't reach any admin route. An access token without `cli` (issued
  before this rule) is 401, so the phone refreshes.
- Extra rules from PLAN.md v0.9 / admin types: staff accounts can't be deleted; you can't suspend yourself;
  user delete needs the typed email; muscles are never deleted (their ids are the apps' 3D mesh contract).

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
| No duplicates | `user_workouts` and `progress_photos` have `UNIQUE (user_id, client_uuid)`; `workout_sets` has `UNIQUE (user_workout_id, client_uuid)`. `PUT` is create-or-replace on those keys inside one transaction. |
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
2. **Redis replay** of the workout sync writes (`app/api/idempotency.py`, built in phase 3, fix round 2026-12-10):
   - **One lock per workout** (`idem-lock:{user_id}:{client_uuid}`, redis-py's `Lock`): C1, C2 and C3 of the
     same workout run one at a time. A second one waits up to 5 s, then gets `429` with `Retry-After: 1` (the
     phone retries).
   - **Only a hash is stored, never a response body** (bodies are health data):
     `idem:{user_id}:{client_uuid}:{workout|sets}` → the sha256 of the body last applied, TTL 24 h. Keys are built
     from the parsed uuid, so `ABC…` and `abc…` are one key.
   - Same body as last applied → the answer is **read back from the database** (C1: the `Workout`; C2: the set
     ids) with status 200 (a repeated create existed by then). Nothing is written.
   - Different body → processed (an edit). Every processed write forgets **both** of the workout's hashes, so after
     a C2, an edit or a delete, an earlier body sent again is applied again rather than skipped.
   - C5 to C11 (imports and heart rate, phase 4a) use neither the lock nor the replay cache: each is one upsert or
     delete keyed by the path, which a repeat simply applies again, so nothing of theirs is kept in Redis.
   - Notification preferences (phase 7) use neither: `PUT /v1/notifications/preferences` replaces the
     person's one row (`INSERT … ON CONFLICT (user_id)`), so a repeat changes nothing and needs no key.
   - Activity (phase 4b) uses neither either: `POST /v1/activity/sync` is one bulk upsert per table keyed by
     (person, day, metric) and (person, platform, record id), and `POST /v1/activity/goals` upserts the one
     active goal per (metric, period), so both are safe to repeat without an `Idempotency-Key`.
   - C3 and C4 are cheap and idempotent, so they are never replayed; C3 runs under the workout's lock and forgets
     its hashes, C4 forgets all of the person's (`idem:{user_id}:*`). Account deletion (phase 10) must do the
     same.
3. `POST` endpoints that create records (food log, coach message, purchase verify, report) will **require** the
   header and keep `{body_sha256, status}` per key; same key + different body → `422 idempotency_key_reused`
   (first phase with such a POST). The phone sends the header on every write; the sync endpoints don't need it
   (the identity is in the path).

A DB table `idempotency_keys` is **not** needed for correctness (layer 1 covers it); it is listed in DATA_MODEL.md
only as an optional audit if Redis loss ever matters for POSTs.

---

## 9. Rate limiting

A Redis moving window from the `limits` package (`MovingWindowRateLimiter`, `limits.aio`, user decision
2026-12-10), wrapped by `app/services/rate_limit.py` (`enforce`, `retry_after`, `failures_reached`). It shares the
app's Redis connection pool (`REDIS_URL`, not the cache Redis) and keeps our key names (`rl:login:{ip}:{email}`).
The check and the hit are one Lua script, so a parallel burst can't pass the limit; refused hits aren't counted,
so waiting `Retry-After` (from the window's reset time, at least 1 s) always works. A Redis error is raised, never
swallowed: an unchecked limit refuses (503 `unavailable`). Key = user id when signed in,
else client IP (uvicorn `--proxy-headers` with `FORWARDED_ALLOW_IPS` set to our load balancer only: on AWS the ALB's subnets, set by `infra/`; staging and prod refuse `*`, which would make the client IP the left-most, client-written `X-Forwarded-For` entry). Phase 1
keeps the limits as constants next to the code that applies them; they move to env settings if a deploy ever
needs different numbers. Starting values:

| Group | Limit |
|---|---|
| `POST /auth/login`, `/auth/admin/login` | 5 / min per IP+email; 20 / hour per IP. Pauses (user rule 2026-12-10, "email + network"): 10 failures for one IP+email in 1 h → 15-min pause for that IP+email; 50 failures for one email from anywhere in 1 h → 15-min pause for the email. Each further failure while the window is full restarts the pause, so continued guessing extends it. A pause still answers 401 `invalid_credentials` (no hint). Failures are counted with the same moving window (atomic), so a pause can't be skipped by racing. Wrong current passwords on `/auth/password/change` count as failures. |
| `POST /auth/password/change` | 5 / min per user |
| `POST /auth/email/change` | 5 / min per user, plus the code send limits in §6.1 "OTP codes" (keyed on the new email). Wrong passwords count as failed sign-ins. Its `/confirm`: 20 / hour per IP, 10 / hour per user |
| `POST /auth/register`, `/auth/password/forgot` | 5 / hour per IP, plus the code send limits in §6.1 "OTP codes" (60 s cool-down per email + purpose, 5 / hour per email, 20 / hour per IP) |
| `POST /auth/verify-email`, `/auth/password/reset` | 20 / hour per IP, 10 / hour and 30 / day per email (phase 1: 5 / hour per IP would lock out a whole mobile-carrier NAT after a few typos; each code also dies after 5 wrong tries) |
| Sync writes (workouts, sets, heart rate, imports, activity, notification preferences) | 120 / min per user (a big backlog after a long offline trip still fits) |
| Workout writes (C1 + C2) | `limits.daily.workouts` (default 100; §15) per user in any 24 h (user decision 2026-12-16, was 50; moving window). A backlog over the cap waits for Retry-After (up to a day) |
| Health uploads (C6 + C9 + `POST /v1/activity/sync`) | `limits.daily.health_uploads` (default 500; §15) per user in any 24 h (`health_day`; decided 2026-12-10, far above a first 30-day import). Counted in the service, only once the upload is valid and allowed (an activity sync: once per call, after the switch check, and only when it stores or deletes something), so a 422 or an all-rejected sync never uses it up |
| New activity sessions | `limits.daily.new_activity_sessions` (default 1,000; §15) per user in any 24 h (`activity_sessions_day`; user decision 2026-12-10). Counts only newly inserted sessions (updates are free), with the `limits` cost of that sync, checked before commit: over it → 429 + `Retry-After` and that sync stores nothing. A first multi-year import fills in over a few days |
| Coach | 10 model answers / min per user (`coach`; fixed replies have none, only `coach.fixed_replies_per_day` stored a day), plus the daily cap `coach.daily_messages` (default 30 model answers per UTC day; 429 `coach_daily_limit`, §16) |
| Subscription verify + restore | 30 purchase checks / hour per user (`purchases`): verify counts one, restore one per distinct proof (each is a store API call) |
| Store webhooks | only refused (401) calls count: 60 / min per IP (`webhooks_refused`). Google's hook checks the OIDC token first and answers 429 only to refused calls past the limit, so a genuine push (from Google's shared addresses, which anyone's Pub/Sub subscription can use) is never refused. Apple's hook answers 429 to every call from the address for the rest of the minute, before the signature check. Forged calls are refused before any store call or write. Best effort: the window is per IP and a forger with many addresses gets more tries, which only cost a signature check each |
| Whole workouts (`GET /workouts?include=sets` and `GET /workouts/{client_uuid}` together) | 60 / min per user (`full_workouts`); heavy to build, so one large account can't slow the server for everyone |
| Other reads | 300 / min per user |
| Admin | 120 / min per staff member (`admin`); uploads 20 / hour; exercise CSV import previews 20 / hour (`admin_imports`) |

Response: `429` with `Retry-After` and error code `rate_limited`. The phone treats 429 as "retry later" (contract).
Keys are `rlw:{bucket}:{who}`; the old limiter's `rl:*` sorted sets are simply ignored (they expire on their own).

---

## 10. Background jobs

**Decided: arq.** Reasons:

- It is **async** and runs the same async SQLAlchemy code as the API (Celery is sync-first; RQ is sync only).
- It uses **Redis**, which we already run (spec §2); no RabbitMQ.
- It is small (cron built in) — right size for one developer. Three worker processes: `WorkerSettings` (default
  queue), `EmailWorkerSettings` (`arq:email`) and `VideoWorkerSettings` (`arq:video`, one job at a time). On a
  host that runs only the web app, the same workers run inside the API process instead (`JOBS_MODE=inline`, §10.2).
- Trade-off: smaller community than Celery, no built-in canvas/chords. We don't need them. Jobs are written to be
  idempotent so a retry is safe.

Jobs:

| Job | Trigger |
|---|---|
| `send_email` (verify code, reset, new sign-in, export ready, account deleted) | enqueue, on its **own queue** `arq:email` and worker (`EmailWorkerSettings`), so a code never waits behind other jobs |
| `process_upload` (by purpose: photos and admin images re-encoded to WebP, admin videos checked with `ffprobe` and re-encoded by `ffmpeg` to MP4; §11a). Videos go to their **own queue** `arq:video` and worker (`VideoWorkerSettings`, `max_jobs = 1`, job timeout 390 s = probe 30 + encode 300 + 60 for storage), so an encode never crowds out photo, image or progress jobs (user decision 2026-12-11). The job reads the row and ends its transaction, runs the file check with **no transaction or lock open**, then locks the row again, re-checks it is still `pending` and writes the outcome in one commit (files it replaced are deleted after). A temporary failure retries twice, then `rejected` / `upload_failed`. The check runs under its **own time limit, 20 s under arq's job timeout** (default worker 300 → 280 s, video worker 390 → 370 s, `CHECK_MARGIN_S`): when it passes, the upload is `rejected` / `upload_failed` (an empty media slot `failed`) and the job ends normally. A job **cancelled** by a worker stopping (a deploy) is not marked: arq runs it again after the restart and the row is still `pending`. Either way ffmpeg's process group is killed | after upload "complete" |
| `refresh_progress_records` (PRs) and `refresh_recovery_cache` for one user | after a workout PUT/DELETE. Each change bumps `progress_rev:{user_id}` and queues a job with that number; a job that finds a newer number returns at once, so a backlog collapses to one rebuild per person. Sync writes and the rebuild take the same per-user advisory lock, so a rebuild never records a set being deleted. A failure is logged and re-raised as its type only (no values or ids) |
| `build_data_export` (built phase 10, `app/worker/jobs/export.py`): locks the row, marks it `building` and commits; reads everything with no lock held in one REPEATABLE READ transaction, writes the zip in a temporary folder (one photo in memory at a time; the JSON deflated, the WebPs stored) and uploads it to `exports/{user_id}/{id}.zip`; then locks the row again and, only if it is still `building` and the account still active, marks it `ready` with `expires_at` (`retention.export_file_hours`) and queues the `export_ready` email (no link: the file is fetched in the app with a 5-minute link). Otherwise (failed by a newer request or the account closing) the file is deleted and no email goes. A failure retries after 30 s and 60 s, then `failed` (logged as its type only). The build has its own limit (`EXPORT_JOB_TIMEOUT_S` 15 min minus 20 s): past it the export is `failed` at once. Failing also deletes a zip the build already uploaded (a missing one is fine; a storage error is logged, the bucket's 1-day rule on `exports/` is the backstop); a cancel (the worker stopping) is re-raised and arq re-runs the job. A rerun of a finished export does nothing | `POST /v1/me/export`; a queue failure there marks the new row `failed` (503) |
| `purge_account` (built phase 10): deletes the `users` row (cascades to every owner row; staff references go NULL), erases the person's report descriptions and the staff's notes on them (the staging files go just before the rows, which are the only record of their keys), then deletes the objects under `users/{id}/` and `exports/{id}/`, the idempotency replays, and marks `deletion_log` purged with an audit row `account.purge` (actor `system`). Rows first, so a storage failure leaves the log unpurged for the sweep | account deletion (`DELETE /v1/me`, admin `users.delete`), job id `purge_account:{id}` |
| `purge_expired` (built phase 10, `app/services/retention.py`): first up to 100 account purges requested over an hour ago that didn't finish (the legal duty), then ended refresh tokens, expired email codes, exports running for over 1 h (→ `failed`), expired export files, old export rows (never a `ready` one), upload rows of any status and their staging files, audit rows and store notifications past `retention.*` (D-9). Unfinished purges go fewest attempts first (`deletion_log.purge_attempts`). Each account and each sweep is isolated: one that fails is rolled back, logged at error level as its error type and tried again the next night, and the rest still run; then the job fails (`PurgeFailed`, naming the failed sweeps). Uploads and export files: the files are deleted first, then their rows, so a storage failure leaves the rows for the next night; when storage refuses part of a batch, each file is tried alone and only the rows whose files went are removed. 1000 rows per statement, one commit each, each on its own index; logs counts only. Inactive accounts are never deleted (D-9) | cron, nightly 21:41 UTC (03:11 IST), timeout 30 min |
| `reconcile_subscriptions` (re-check entitlements near expiry) | cron, hourly (minute 17). App Store rows whose period ends within a day or ended in the last 60 days, unchecked for an hour, 50 a run (arq timeout 10 min): asked again from Apple's status API with no transaction open, then each row is locked, updated and committed on its own (a notification applied meanwhile is never overwritten, and an outage keeps what is done). Google rows can't be asked again (only the token's hash is kept), so they follow the notifications; one more than a day past its period is labelled `expired` (access already ended with the period; `on_hold` is left to the store). A store outage fails the run (logged as its type only) and the next hour tries again |
| `refresh_admin_dashboard` (KPIs) | cron, every 15 min |

### 10.1 Email (decided 2026-12-10: provider-neutral SMTP, D-5)

- **One interface, two clients** (`app/clients/email.py`), picked once when the email worker starts
  (`EMAIL_BACKEND`; the email worker's own startup opens no database): `ConsoleEmail` (dev default; prints the email, refuses any `ENV` but `dev`) and `SmtpEmail`
  (`aiosmtplib`). Any provider with SMTP works (SES, Postmark, Resend, ...), so D-5 only has to pick one.
- **Settings:** `SMTP_HOST`, `SMTP_PORT` (587), `SMTP_USERNAME` + `SMTP_PASSWORD` (both or neither),
  `SMTP_FROM`, `SMTP_SECURITY` (`starttls` default, `tls` on port 465, `none`), `SMTP_TIMEOUT_S` (10, 1–60; port
  1–65535). `tls` with port 587 is refused (587 is the STARTTLS port). Staging and prod refuse to start with
  `console`, without host or sender, with `none`, or with a placeholder (`change-me`) SMTP username or password.
  Certificates are always verified.
- **Templates:** Jinja2 files in `app/templates/email/`: `base.html` / `base.txt` plus an `.html` and a `.txt`
  per email (`verify_email`, `reset_password`, `change_email`, `email_changed`, `new_sign_in`, `account_exists`, `export_ready`). HTML is autoescaped and a
  missing param fails the send (`StrictUndefined`). The client's name in `new_sign_in` ("the app", "the admin
  site") is the `client_names` setting (§15, editable in the admin), resolved by the API when it queues the
  email and passed as the `client_name` param, so the email worker still needs no database. Rendered once per send; console prints the text part, SMTP
  sends `multipart/alternative` (stdlib `email.message.EmailMessage`). Previews: `docs/email-previews/`
  (`make email-previews`; a test keeps them current).
- **Look:** Look B light tokens with a dark-mode block (`prefers-color-scheme` + Outlook `[data-ogsc]`/`[data-ogsb]`);
  hex values only in `base.html`'s colour block; table layout, max 600 px, inline styles; text wordmark
  ("workout" ink, "IQ" spark), no web font; the code in a large, copyable panel. No images, links, tracking,
  scripts or forms by default: `EMAIL_LOGO_URL` adds a logo and `APP_PUBLIC_URL` an "Open workoutIQ" button
  (https only, never with a code or token). The English copy is interim (D-5 copy, content-curator).
- **Failures:** a temporary failure (`aiosmtplib.SMTPException` incl. 4xx, `OSError`, `TimeoutError`) raises arq
  `Retry` after 30 s, then 60 s (`max_tries` 3). A permanent refusal (5xx) is not retried, and neither is any other
  error (a template bug, a bad header): it fails on the first try. Retries don't extend the job's `_expires`, so an
  email never goes out after its code has died (10 min). No new limits: the code send limits (§6.1) cap volume.
- **Logs:** `email_sent`, `email_failed` (error type, try), `email_rejected` (SMTP reply code), each with the
  template only. Never the address, code, body or the server's reply text (it can quote the address); the job's
  exception is re-raised without it.

### 10.2 Jobs inside the API (`JOBS_MODE=inline`; user decision 2026-12-18)

For FastAPI Cloud (DECISIONS D-1 note 2026-12-18), which runs only a web app: no worker process, no system
packages, instances stopped when idle. `JOBS_MODE` is a deployment setting (env var; default `worker`, which is
everything above, unchanged).

- **How:** the API's lifespan starts the arq workers of `app/worker/main.py` inside its own process
  (`app/worker/inline.py`): the default worker and the email worker, plus the video worker only when
  `VIDEO_ENCODER_URL` is set. Same jobs, timeouts, retries (`max_tries`, `Retry` defers), `max_jobs` and
  `keep_result = 0`; each runs its normal startup once, with the API's settings. Jobs still go through Redis, so
  every call site queues as before and the de-duplication by job id is arq's, across instances. Each worker has
  its own Redis client; arq's poll loop is started again 5 s after a Redis error (the arq command would exit).
- **Timed jobs:** arq's cron doesn't run inline (no clock runs on a stopped instance). An outside scheduler
  (cron-job.org or a GitHub Actions schedule) calls `POST /api/v1/internal/cron/{job}` with header
  `X-Cron-Secret` = `CRON_SECRET` (API.md §17): `reconcile_subscriptions` hourly at minute 17, `purge_expired`
  nightly at 21:41 UTC. The route queues the job with the fixed id `cron:{job}` (202 `{job, queued}`), so a call
  while one is queued or running starts nothing. `report_queue_depth` (the metric and its alarm) doesn't run.
  Staging and prod refuse `JOBS_MODE=inline` without a real `CRON_SECRET` (32+ bytes, no placeholder), and a
  placeholder one in any mode.
- **Videos:** the API process has no ffmpeg and not the memory of an encode (up to 1.5 GiB), so without
  `VIDEO_ENCODER_URL` a video upload start answers 503 `video_uploads_off` (images are unaffected), and staging and
  prod no longer require the encoder in this mode. With it, the in-process video worker sends the file to the
  encoder as before (holding the upload and the clean MP4 in memory, up to `uploads.video_max_mb` each).
- **Shutdown:** the workers stop taking jobs; running jobs get 20 s (`STOP_GRACE_S`) to finish; the rest are
  cancelled and arq queues them again (a cancel is retried, §10 table).
- **Known risks** (nothing is lost while Redis keeps the queue; work can be late):
  - Jobs run only while some instance runs. One queued in a request (an email code) normally runs within a
    second, but a retry due later (email 30 / 60 s, upload 10 / 20 s, export 30 / 60 s) waits for the next
    instance; an email whose 10-minute `_expires` passes first is dropped (the person asks for a new code).
    If the host throttles the CPU between requests, jobs slow down too: check on FastAPI Cloud.
  - An instance stopped mid-job past the grace period: arq runs the job again (a hard kill: once its in-progress
    key expires, the job's timeout + 10 s). What recovers what: an upload stays `pending` and its check runs again
    (calling `complete` again also queues it); an export stays `building` and runs again, and the nightly sweep
    fails an export running for over 1 h (a new request then works); an account purge runs again, and the nightly
    sweep re-runs unfinished purges; the nightly purge and the hourly reconcile commit batch by batch, so a cut
    run loses nothing and the next call goes on.
  - A missed scheduler call isn't made up: the next hour or night runs as usual (GitHub Actions schedules can
    be late or skipped under load; cron-job.org is more punctual).
  - Each instance holds two more database pools (the default and video workers' engines: SQLAlchemy's 5 + 10
    each) and three more Redis clients; the workers poll Redis 4 to 6 times a second. Size the Supabase and
    Redis Cloud connection limits for that.
  - No queue-depth metric, so no "queue stuck" alarm.

---

## 11. Files and media (spec §2 "S3-compatible", §27 "secure file upload", "private media access")

- **Local:** the native MinIO binary on localhost (`make minio`; DECISIONS D-12). **Prod:** AWS S3 in Mumbai
  (D-1). The app uses only the S3 API (`app/clients/storage.py`, `aioboto3`, behind the `Storage` interface; tests
  use `MemoryStorage`, one test runs against MinIO).
- **Images are sent to the API in one request** (user decision 2026-12-20): PUT `/v1/progress-photos/{client_uuid}`,
  `/v1/me/avatar`, `/v1/admin/media/{exercise_id}/image`, the file as the body. The service reads it into memory
  while counting (5 MB ceiling; only these routes take more than 1 MB of body besides the workout sync:
  `ROUTE_BODY_LIMITS`), runs the pipeline (§11a), stores only the clean copy and answers. No database connection
  is held while the file comes in or is checked. `app/services/image_body.py` bounds it: 8 images at once per
  process, 2 per person (else 503 + `Retry-After`), 1 minute to send one. From before its file is read until it is
  stored a photo has a `pending` `media_uploads` row without a staging key: a delete, or a newer try, deletes the
  row, and nothing is kept then. If storing fails the answer is 503 `upload_failed`, and the files written are
  deleted while the row is still that try's (a newer try writes the same names).
- **Staged uploads**: admin videos, and photos of installed apps that don't have the version above yet (the photo
  part goes once everyone has it: `pending.md`). The flow (videos
  with their own `…/uploads/{id}/complete` and `GET …/uploads/{id}` under `/v1/admin/media`):
  1. the client asks to upload (`POST …/uploads` with `content_type` and `size`, **no file name**) → the server
     checks the size limit, creates a `media_uploads` row (`awaiting_upload`, 1 h) and returns a **presigned PUT
     URL** (5 min) to `staging/{upload_id}` in the private bucket. Content-Type and the exact Content-Length are
     signed, so the PUT can't send another size (a stricter form of a content-length range);
  2. the client PUTs the file;
  3. the client calls `/v1/uploads/{id}/complete` → `pending`, and the worker's `process_upload` job runs the
     pipeline (§11a): `ready` (the clean copy stored under a random key, `result` filled) or `rejected` with a
     `reason`. The outcome is committed first; then the staging object (and a replaced avatar) is deleted, so a
     failed commit never leaves a row pointing at a deleted file. A temporary storage or database failure is
     retried (arq `Retry`, 10 s then 20 s); after the 3rd try the upload is `rejected` with `upload_failed`, so it
     never stays `pending`. `complete` again while `pending` queues the check again (one job id per upload).
- **A progress photo is (user_id, `client_uuid`)**, like a workout (§7.2; API.md §11 has the answers). Starts of one
  photo run one at a time (an advisory lock); a worker saving a photo holds its `media_uploads` row. So a start or
  a delete takes that row **first** and only then looks for the photo: it either sees the photo, or the worker finds
  its upload gone and keeps nothing. The files are named by the photo's `client_uuid`, so a new try writes
  over what a failed one left and a delete always finds it, with or without a row; a start waits for a running delete. `DELETE /v1/me/avatar` and a new
  avatar start delete the person's avatar uploads first for the same reason, so the last choice wins. A
  file PUT through a link that outlived its upload is never read and goes with the bucket rule below.
- **Bucket lifecycle:** the private bucket expires `staging/` objects after 1 day (`scripts/create_bucket.py`,
  checked by `tests/integration/test_storage_s3.py`), which removes any staging file the worker couldn't. Phase 11
  sets the same rule on the production bucket, with **S3 Block Public Access on and Object Ownership
  `BucketOwnerEnforced`** (no ACLs; D-5 security review note).
- **Public** objects (published exercise images/videos): served via CDN with long cache headers (spec §28 "CDN
  delivery", "asset caching"). Phase 9 keeps the admin's kept files in the private bucket
  (`exercises/{exercise uuid}/{kind}/{uuid}.webp|mp4`, sha256 in `media_files`); the public bucket or CDN origin
  and the links in the catalogue come in phase 11. Until then an exercise's current **video** is served without
  sign-in through `GET /v1/exercises/{exercise_id}/video` (published exercises only; 2026-12-29): a 302 to a
  15-minute presigned GET (`video/mp4`), the redirect cached 5 min; the snapshot's `media` names it with the
  file's version (API.md §6). The 3D body is not served (D-22).
- **Private** objects (progress photos, profile photos, exports): the private bucket, never public; read through
  **short presigned GET URLs** (5 min) issued only to the owner (spec §18 "private progress photos"); another
  person gets 404. Keys are `users/{user_id}/photos/{client_uuid}.webp` (the phone's id, accepted only as a UUID; never a user-supplied name).
- **Serving.** Stored objects get a fixed `Content-Type` (`image/webp`) and `Content-Disposition: inline;
  filename="file.webp"`; presigned GETs also fix both (`ResponseContentType`, `ResponseContentDisposition`). S3
  can't add `X-Content-Type-Options: nosniff` to a presigned GET: production adds it with a CloudFront response
  headers policy (phase 11); the fixed image type already keeps browsers from sniffing a script.

### 11a. File uploads: the shared pipeline (user rules 2026-12-10)

Every uploaded file goes through `app/services/file_checks.py` before anything of it is stored
(images sent to the API) or visible (staged files, in the worker).
Admin images reuse it whole; admin videos (phase 9) reuse its size, sniffing and marker steps and add their own
(7, 8 and 10 below; step 9, the 3D model check, went with the server's 3D model, D-22). The worker's
`process_upload` picks the check by the upload's purpose (`app/worker/jobs/uploads.py`); each route answers only
its own uploads (the uploader's, of that purpose).

1. **Size**: an image sent to the API is counted while it is read (`uploads.photo_max_mb`, default and ceiling
   5 MB). A staged upload's start refuses a larger `size`, the PUT is signed for that exact length, and the worker
   checks it again with a HEAD request before downloading.
2. **Real type from the bytes only.** `puremagic` (pure Python, no system library; replaced python-magic 2026-12-18 for FastAPI Cloud) sniffs the MIME type; allowed: `image/jpeg`,
   `image/png`, `image/webp` (HEIC/HEIF would need `pillow-heif`; the phone converts to JPEG). The API never
   takes or stores a file name, and no code looks at one; the declared Content-Type only signs the PUT. Pillow
   may then read the file only as the sniffed format. Anything else → `file_type_not_allowed`.
3. **No hidden content** → `file_has_hidden_content`:
   - nothing after the image's real end beyond 16 bytes of padding: PNG after `IEND` (chunk walk), JPEG after
     the EOI that ends the image (segment walk, so FFD9 bytes inside an appended payload don't fool it), WebP
     after the RIFF length;
   - no markers where text can hide: XMP, ICC, PNG `tEXt`/`iTXt`/`zTXt` (decompressed), JPEG COM and APPn
     segments, **every other PNG chunk** (all but IHDR, PLTE, IDAT, IEND, and the ones read decoded above) and
     **every other WebP chunk** (all but VP8, VP8L, VP8X, ALPH, ANIM, ANMF and EXIF), the EXIF **text** tags, and
     the trailing padding. EXIF text is read as text: ASCII tags as they are, the Windows XP* tags as UTF-16, and
     UserComment by its charset (`UNICODE` as UTF-16 in either byte order); binary tags such as MakerNote are
     not searched. Markers (case-insensitive): `<script`, `<?php`, `<?=`, `<%`, `<html`, `<svg`, `<iframe`,
     `javascript:`, `#!/`, the EICAR test string; and as written: `\x7fELF`, `PK\x03\x04`, `%PDF-`, and `MZ`
     whose header points to a `PE\0\0` signature.
   - Never searched: compressed pixel data, the raw EXIF block (it holds a compressed thumbnail) and binary EXIF
     tags. In near-random bytes a 3-byte marker turns up about once per 16 MB and a 4-byte one once per 4 GB, so
     searching them would refuse real photos; whatever hides there is gone after the re-encode. Encoded payloads
     (base64, hex, compressed) are not looked for by markers at all: the re-encode is what covers them (D3
     security review note).
4. **Safe decode.** `Image.MAX_IMAGE_PIXELS` = 40 MP and the pixel count is checked before decoding
   (`file_too_large`); one frame only (animated → `file_type_not_allowed`); `verify()`, then a fresh open and
   `load()` (truncated or corrupt → `file_unreadable`). **Memory:** one image is decoded at a time per
   process, in a thread of its own (`CHECK_THREAD`), a JPEG is decoded with libjpeg's draft mode already reduced towards the
   stored size, and the resize and EXIF rotation work in place. Ten 40 MP JPEGs checked at once peaked at 619 MB
   RSS (5032 MB before the change); PNG and WebP have no draft mode and decode whole (a 40 MP WebP
   took 600 MB), so they may have at most 12 MP (`WHOLE_MAX_PIXELS`), else `file_too_large`.
   The same goes for any JPEG but a baseline one with a single scan of all its channels (for the others libjpeg
   first holds the whole image: 344 MB at 40 MP), and for one still over 12 MP after the reduced decode; more than 30 scans (`MAX_JPEG_SCANS`) are refused, as each costs a pass over
   the image (20,000 tiny ones took 50 s). Anything the libraries stumble over is `file_unreadable`.
5. **Re-encode** from pixels only: WebP at `image_sizes.webp_quality` (default 85) and the sizes in force when
   the check runs
   (default ≤2048 px with a 400 px thumbnail, avatar 512 px, no thumbnail; images already stored keep their size), upright from the EXIF orientation, with no EXIF, GPS, XMP, ICC or comments; transparent images are laid on white. This is the main
   protection: only pixels survive. Only the re-encoded files are kept.
6. **Refusals** log `upload_refused` with the reason and a sha256 prefix only (a security event; no content,
   name or person). No antivirus engine (user decision 2026-12-10, D-14): images and videos are re-encoded.
7. **Admin exercise images** (D-14, 2026-12-11): ≤ `uploads.image_max_mb` (5 MB), the shorter side ≥
   `uploads.image_min_px` (600 px, checked on the original before any resize; `image_too_small`), then steps 2–5
   with the `image_sizes` in force (WebP ≤ 2048 px, no thumbnail). A slot keeps every version.
8. **Admin exercise videos** (`app/services/video.py`, D-14): ≤ `uploads.video_max_mb` (100 MB); the type sniffed
   from the bytes, MP4 or WebM only; **no hidden content** (else `file_has_hidden_content`): MP4's top-level boxes
   must be on an allow-list (`ftyp`, `moov`, `mdat`, `free`, `skip`, `wide`, `uuid`, `pdin`, and `moof`, `mfra`,
   `sidx`, `styp` for fragmented MP4), cover the file exactly, have no size 0 ("to the end of the file"), and
   the padding boxes (`free`, `skip`, `wide`, `uuid`) carry no marker from step 3; WebM's top level is only the
   EBML header and the Segment (no Void), ending at the file's end. Then **ffprobe** (`-show_entries` with only
   the fields the checks read): every video and audio stream's codec on the allow-list (H.264, HEVC, VP8, VP9,
   AV1, AAC, Opus, Vorbis, MP3; else `file_type_not_allowed`), a video stream (not cover art), a duration (a
   WebM recorded live has none: `file_unreadable`), duration ≤ `uploads.video_max_s` (60 s; `video_too_long`),
   first frame ≤ 4K. Tags are **not** asked for (one can be any size; the re-encode drops them), and ffprobe's
   output is capped at 1 MB (`MAX_STDOUT_BYTES`; more → `file_unreadable`, process killed). Then **ffmpeg re-encodes** to MP4:
   H.264 (`veryfast`, CRF 23, yuv420p, at most 1920 px on the longer side, even sizes), AAC 128 kb/s stereo or
   no audio, the first real video and audio stream only, `-map_metadata -1 -map_chapters -1 -sn -dn`, **no
   encoder strings** (x264's settings SEI removed with `-bsf:v filter_units=remove_types=6`, the sample entry's
   compressor name emptied with `-metadata:s:v encoder=`, bitexact muxer and codecs; a test checks the file has no
   `x264`, `Lavc` or `Lavf`), `+faststart`. Only the re-encoded copy is kept. **ffmpeg / ffprobe safety:** an
   argument list, never a shell; input only from a private temp file with a fixed name; the sniffed demuxer
   forced (`-f mov` with `-enable_drefs 0`, or `-f matroska`), so a playlist (HLS, concat) is never read as one
   and an MP4 never follows its external references; `-protocol_whitelist file`; **`-codec_whitelist`** as an
   input option on both (decoder names: `h264,hevc,vp8,vp9,libdav1d,aac,opus,vorbis,mp3float,mp3`; ffprobe
   then refuses to open any other, so such a file is `file_unreadable`, a subtitle track or cover art
   included); **`-max_pixels`** 4K on the decoder, so
   a small first frame can't hide 8K frames (larger frames are dropped or stop the decode); `-nostdin`; time
   limits (probe 30 s, encode 300 s); `prlimit` before exec: 1.5 GiB address space, CPU seconds, output file size
   (= the upload limit; over it → `file_too_large`); 2 threads; **no environment but `PATH=/usr/bin`** (no
   secrets inherited); **its own process group**, killed (SIGKILL) and waited for whenever the call ends early
   (time-out, job cancelled). The worker image installs ffmpeg (`docker/Dockerfile`, target `worker`).
   **Phase 11 (user decision 2026-12-11, built 2026-12-12):** the encoder runs in its own container with no
   network and no secrets (`app/encoder.py`, `uvicorn app.encoder:app --port 8080`, the worker image); the video
   worker sends it the upload's bytes and takes back the clean MP4 (`app/clients/video_encoder.py`,
   `VIDEO_ENCODER_URL`; unset in dev and test, where ffmpeg runs in the worker. Not required in staging and prod
   since 2026-12-18 (user): unset there, video uploads answer 503 `video_uploads_off`, as with inline jobs).
   On AWS it sits in isolated subnets: inbound only from the workers, outbound only to the ECR/logs endpoints and
   S3, no task role, read-only root file system.
10. **Staff who lost access** (user decision 2026-12-11, security M4): before an admin image or video is
   kept, the worker checks, under the row lock, that the uploader's account is still `active` and their role
   still has the matrix permission (`media.create`; the same `admin_demo.json` matrix the API reads). Otherwise the upload is `rejected` with `forbidden` and nothing is kept.
11. **Exercise CSV imports** (2026-12-25, `app/services/admin/exercise_csv.py`): text, not a file kept. ≤ 4 MB
   (read capped and timed like an image); only the bytes decide: puremagic must find **no** known type (an .xlsx
   is a zip, a PDF, JSON, XML … → `file_type_not_allowed`), strict UTF-8 (a BOM is fine) and no control
   characters but tab and line breaks (else `file_type_not_allowed`), none of step 3's markers in the whole file
   (`file_has_hidden_content`), then a strict CSV parse (`file_unreadable`). Each row is then only a form body:
   the single create / update's checks; nothing of the file is stored (the preview's parsed rows wait in Redis
   for 15 minutes). Refusals log `upload_refused` as in step 6.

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
  `/readyz` is the load balancer's health check: 503 only when the database or Redis fails. The migration
  state is reported (`"migrations": "fail"` when the code's head and the database's differ) but doesn't fail
  it, because old tasks serve a newer schema during every deploy and after a rollback (expand → migrate →
  contract); it logs `migrations_not_at_head` instead (an alarm after 15 minutes), and the deploy's smoke test
  requires `"ok"` (phase 11 review B1).
- **Metrics (phase 11):** taken from the log lines by CloudWatch metric filters (`infra/modules/workoutiq/
  observability.tf`), so the app has no metrics endpoint or client: request count and latency p50/p95 (from
  `request` lines, health checks left out), 5xx, coach tokens in/out (`coach_answer`), and the jobs waiting on
  each arq queue (`queue_depth`, logged every minute by the worker's `report_queue_depth`). One dashboard per
  environment; alarms (email) on 5xx rate over 5 %, `/readyz` failing (the load balancer's health check), the code
  and the schema at different migrations for 15 minutes, a queue stuck for 15 minutes or the worker not
  reporting, a failed weekly backup, database storage at 80 %, and the monthly budget.
- **Log retention:** 30 days searchable in CloudWatch, plus a copy streamed to S3 and kept 1 year in Glacier
  (D-9, user 2026-12-12).
- **Errors (D-13):** no error tracker since 2026-12-18 (user): exceptions are logged only. Before: Sentry on staging and prod (`app/clients/error_tracker.py`, initialised in
  `create_app` and when the worker module loads). Only the exception type, the stack (no local variables), the
  route template (never the path) and the release are sent; bodies, headers, cookies, query strings, users, log
  lines and job arguments are never collected, and `scrubbed` keeps only an allow-list of event fields.

---

## 14. Versioning, pagination, search, language

- **Versioning:** everything under `/api/v1` (spec §23). Additive changes (new fields, new endpoints) stay in v1.
  A breaking change gets `/api/v2` for that router only, and v1 stays for at least two app releases. Clients
  must ignore unknown fields.
- **Pagination:** cursor-based for growing personal lists (history, meals, measurements, coach messages, audit):
  `?limit=50&cursor=<opaque>` → `{ "items": [...], "next_cursor": "…" | null }`. Keyset on
  `(started_at DESC, id DESC)` etc., so pages stay stable while new workouts arrive (fastapi-pagination with
  sqlakeyset; the cursor is a checked sqlakeyset bookmark, no COUNT). The catalogue uses the same envelope with
  `limit` up to 500 and adds `total`. Admin lists (2026-12-25) search, filter, sort and page on the server, 25 rows
  by default, with `total` (API.md §19 "Lists"): `AdminListParams` + `app/repositories/admin_lists.py`, keyset on
  (sort value, id) for people, audit, reports, subscriptions and notifications, offset for the catalogue's (which
  also jump to a `page` number; keyset lists go page by page, 2026-12-25); the cursor carries a hash of the query
  it belongs to. The catalogue's
  opaque cursor is an offset (fastapi-pagination limit/offset behind our `CataloguePage`): the catalogue only
  changes with a new catalogue version, and a version change also changes every ETag. Both page types live in
  `app/core/pagination.py`; a cursor the server didn't issue is 422 `field_invalid`.
- **Search and filtering** (spec §10): exercises by `q` (name, Postgres `pg_trgm` similarity + `ILIKE`),
  `muscle`, `group`, `equipment`, `difficulty`, `category`, `type`; foods by `q`, `diet`, `category`.
- **Language:** English only (user, 2026-12-23; Hindi removed). `Accept-Language` is ignored
  and catalogue text is the seed's English. App UI copy is **not** served by the API (it stays in the apps).
  Error and message texts are copy keys, so they need no server translation.

---

## 15. App config and maintenance

The `configuration` table (DATA_MODEL §14; admin Config screen, API.md §19 `config.*`) holds settings the admin
changes without a deploy. `coach_enabled`, `form_check_enabled`, `maintenance_message`, `min_app_version`,
`grievance_contact` and `limits.workout` are served to the phone by `GET /v1/meta/app-config` (no auth, cached
60 s). The phone decides what to show. The server itself enforces `coach_enabled` (coach endpoints return 503
`coach_disabled`) and the `limits`. There is no server-side "maintenance mode" that blocks requests — not asked
for by the sources.

- **Reading.** `ConfigCache` (`app/services/meta.py`, one per API process) reads every row at most once a minute
  and keeps the values checked and typed; requests don't touch the database for them. An admin change applies
  at once in the process that saved it and within 60 s in the others. A saved object without a newer field reads
  that field's default, so adding one needs no migration.
- **Limits.** `limits.workout` (heaviest set, most reps or seconds, longest workout / import / activity
  session, most exercises, most sets per exercise) and `limits.daily` (workout writes, health uploads, new
  activity sessions per person per 24 h; §9; ceilings 2× the defaults, user decision 2026-12-10). Each value
  can only be set inside `limits_ranges` (`CONFIG_RULES`, `app/schemas/meta.py`); a workout range's ceiling may not pass the upload schema's bound (the database CHECKs hold
  the same numbers; startup refuses a range over it). The upload schemas keep the ceilings, so parsing stays
  bounded; the services check the configured value and answer the same 422 `validation_failed` with the same
  `fields` paths (`exercises[0].sets[3].kg`, `{max}` = the configured value). Activity sessions keep their
  per-row `out_of_range`.
- **What is a setting** (user rule 2026-12-10): every product setting is a key here; security and protocol
  bounds stay code. docs/CONFIGURATION.md lists each constant with its reason, and a test fails on a new number in
  `app/services` or `app/api` that isn't listed. Phase 5 added `image_sizes`, `plans`, `uploads` and
  `limits.daily.new_meals`; the upload worker keeps its own `ConfigCache`. Phase 10 added `retention` (D-9) and
  made `grievance_contact` an editable object (D-11).
- **A setting production needs** (D-11, phase 10): with `ENV=prod` the API refuses to start while
  `grievance_contact` is null, like a placeholder secret. Because the admin site needs a running API,
  `python -m app.seed --set KEY JSON` saves one setting from the shell, checked like the admin's edit and audited
  as `system`.
- **Defaults and rules in code** (user decision 2026-12-10): `CONFIG_DEFAULTS` and `CONFIG_RULES` beside
  `CONFIG_TYPES` in `app/schemas/meta.py` are the only definition. `ensure_config_defaults` gives every
  `ConfigKey` a row with its default at API startup and in `make seed` (insert-if-missing, so admin values
  stay; a failure at startup is logged and the cache falls back to the code defaults). `admin_demo.json
  app_config` is for the admin's demo mode only and must equal the code (a test checks it).
- **Ranges** (`CONFIG_RULES limits_ranges`; the admin gets them from `GET /v1/admin/config`):

  | Limit | Floor | Ceiling | Default |
  |---|---|---|---|
  | `workout.max_kg` | 100 | 1000 | 1000 |
  | `workout.max_reps` | 600 | 3600 | 3600 |
  | `workout.max_duration_s` | 3600 | 86400 | 86400 |
  | `workout.max_exercises` | 10 | 60 | 60 |
  | `workout.max_sets_per_exercise` | 10 | 100 | 100 |
  | `daily.workouts` | 10 | 100 | 100 |
  | `daily.health_uploads` | 50 | 1000 | 500 |
  | `daily.new_activity_sessions` | 100 | 2000 | 1000 |
- **Text rules** (security review 2026-12-10): `min_app_version` matches `min_app_version_pattern`
  (`^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$`, matched with `re.ASCII`); `maintenance_message` refuses what
  `maintenance_message_forbidden_pattern` matches (`[\x00-\x09\x0b-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]`:
  C0 controls but the newline, so tab and CR too, DEL, C1 controls, bidi overrides and U+2028/2029); line
  breaks stay; `client_names` values are stripped first (a name of spaces is refused, the stripped value is
  stored) and then
  match `client_name_pattern` (`^[\p{L}\p{M}\p{N} ()'’-]+$`: letters, combining marks,
  digits, space and `( ) ' ’ -`; no `.`, `/`, `:`, `@`, so no URLs, domains or addresses, and no format or
  separator characters). The server reads it with the `regex` package and the admin with `RegExp(…, "u")`,
  which treat `\p{…}` the same; the standard `re` has no `\p`.
- **Lowering a workout limit is risky.** The phone saves workouts offline and syncs them later; one saved under
  the old limit is refused with 422 once the limit is lower, and the phone keeps it as failed. The phone should
  read `limits.workout` and check before saving, and the admin should only lower a limit with care (raising is
  safe).

---

## 16. AI coach proxy (spec §14, `coach.json`)

Built 2026-12-11 (phase 6). Provider (DECISIONS D-2): **Groq through LangChain** (`langchain-groq` `ChatGroq`,
`astream`), behind `app/clients/ai.py` (`CoachAI`: `stream(messages, max_tokens)` yields text pieces, then one
`Usage {tokens_in, tokens_out}` from the stream's usage metadata). `GroqAI` when `AI_API_KEY` + `AI_MODEL` are
set; without a key, dev and test use `FakeAI` (labelled fake answers, no network) and staging / prod answer
503 `coach_disabled`.

```
phone ──POST /v1/ai-coach/chat (SSE, Idempotency-Key)──▶ api
   0. Idempotency-Key claimed in Redis (`ik:{user}:coach:{key}` → {body_sha256, answer_id}, 5 min); when the
      response ends (a background task of the EventSourceResponse, which also runs when the phone hung up
      before the stream started) it is made 24 h if the answer was saved, else released; a model answer that
      never started then also gives the day's message back. A repeat replays the saved answer (any plan)
   1. auth; the question: `message` (no NUL / lone surrogate), or a chip's label (`prompt_id`) → 422
   2. fixed replies, in coach.json `fixed_reply_order` (self_harm, red_flag, safety; first match wins), on the
      NFKC-normalised text without invisible format characters → that group's reply, no model call, saved in
      the conversation (locked FOR KEY SHARE before the day's count; one that is gone or not the caller's →
      a new conversation, never 404). On ANY plan and also with the coach off (user decision A, 2026-12-11):
      an emergency reply is never refused, and has no per-minute limit or budget. Stored up to
      coach.fixed_replies_per_day per person and UTC day (coach_usage_daily.fixed_replies, the same atomic
      upsert as the daily cap; decision D); past it the reply streams unsaved and the key is released.
      self_harm (decision E): the person's words are never stored (empty content, NULL title), only the reply
   3. premium check (coach.json access = "premium") → 403; coach_enabled and an AI client → 503 coach_disabled;
      10 model answers / min (§9) → 429 rate_limited
   4. monthly budget: coach_spend_monthly.cost_inr for this UTC month ≥ coach.monthly_budget_inr → 503
      coach_quota_reached; the conversation (own only, locked FOR KEY SHARE until the commit) → 404; daily cap:
      one atomic upsert on coach_usage_daily (messages < coach.daily_messages) → else 429 coach_daily_limit
   5. build context: ONLY experience, equipment, goal, active program name, last 4 weeks' strength workouts per
      muscle group (no notes, no heart rate, no body measurements, no name, no email); plus the conversation's
      last 6 model messages (fixed replies and failed exchanges left out)
   6. save the question as kind `error` (it becomes `model` when its answer is kept, so a stream that never
      ran leaves no lone question), commit (no connection held while streaming), then stream from the provider with the
      system prompt (fitness only, no diagnosis, no injury treatment, estimates labelled, refer to a
      professional, reply in English) and max_tokens = coach.max_output_tokens
   7. when the stream ends — also on a provider failure or when the phone hangs up (sse-starlette closes the
      event generator; `aclosing` passes that on to the coach's generator and the provider's stream, and the
      save runs in a shielded cancel scope, before the request ends) — first charge the day's tokens and cost
      and the month's spend (committed on their own: the provider is owed even if the chat is gone), then, if
      the conversation still exists (locked FOR KEY SHARE) and a word was sent, save the answer (what was sent)
      with its tokens and mark the question `model` (unless the provider failed). An answer without a word is
      not saved and gives the day's message back
  ◀── text/event-stream: meta {conversation_id, message_id} · delta {text}… · done {kind, tokens} | error {code}
```

- The **API key** lives only in the server env (`AI_API_KEY`, a `SecretStr`); never in the app, never logged,
  never in an error or response (a provider failure is logged as its exception type only). Staging and prod
  refuse a placeholder key. LangSmith tracing would send chats to a third party: a non-empty
  `LANGSMITH_TRACING`, `LANGSMITH_TRACING_V2`, `LANGCHAIN_TRACING` or `LANGCHAIN_TRACING_V2` in the process
  environment stops startup, and `langsmith.configure(enabled=False)` turns it off in code. `GROQ_LOG` is refused,
  the `groq`, `httpx`, `httpcore`, `langchain*` and `langsmith` loggers stay at WARNING whatever `LOG_LEVEL` is,
  and staging / prod refuse `LOG_LEVEL=debug` (library debug lines hold request bodies, i.e. the prompt).
- **Cost limits** (config key `coach`, admin-editable, DECISIONS D-2): 30 model answers per person per UTC day,
  800 output tokens per answer, ₹5,000 a month for everyone. The token prices that turn usage into rupees are
  config too (placeholders until the user sets them). The budget is a hard stop between answers; answers already
  streaming when it is reached finish, so the overshoot is at most a few answers. The month's spend is its own
  table (`coach_spend_monthly`, one row per month, no user id), so deleting an account doesn't lower it.
- Every model answer is labelled in the app ("AI-generated · not medical advice", user decision C): the server
  gives `kind: model` in `done` and in `CoachMessage` for that.
- The self-harm, red-flag and safety regexes are read from `coach.json` at startup (not copied into Python), and the
  `fitzone-design/tools/check_coach.py` English, Hindi and Hinglish cases are the server's tests
  (`tests/unit/test_coach_guard.py`, and every case through the API in `tests/integration/test_coach.py`).
- Replies are English only; the patterns still catch Hindi and Hinglish messages (kept for safety).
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
| SSRF (API7) | The server never fetches client-supplied URLs; uploads go to storage keys we choose |
| Misconfiguration (API8) | Security headers, CORS allow-list, debug off, docs (`/docs`, `/openapi.json`) on in dev only, non-root container |
| Inventory (API9) | One OpenAPI file, `make openapi` → `docs/openapi.json`, committed; CI fails when it is out of date (phase 11). The walk-through with a test per item: [SECURITY.md](SECURITY.md) |
| Unsafe consumption (API10) | Store webhooks verified (Google Pub/Sub OIDC token: Google's keys via PyJWT's cached `PyJWKClient`, audience, issuer, service-account email + `email_verified`; Apple: signed JWS chain to Apple Root CA G3, bundle id, via `app-store-server-library`). A webhook only says "look again": the state always comes from the store's server API (REVOKE / SUBSCRIPTION_REVOKED end access at once; a refund ends it only if the store no longer grants the period). No database transaction or row lock is held while a store is asked (deadlocks, pool exhaustion); one purchase's writes serialise on an advisory lock, restores take them in sorted order. Each store answer carries the database time it was asked (`clock_timestamp()`); a row holding a later answer or notification (`last_verified_at`) drops it, and a refund that arrives during a verify's store call makes it ask once more. **Play purchase acknowledgement:** the phone's `completePurchase`, only after `/verify` returns 200 (never the server); Google refunds a purchase not acknowledged within 3 days, so an unverified purchase is never kept by mistake. A purchase naming another account (appAccountToken / obfuscatedExternalAccountId) is refused (409); on the live server store test purchases give Premium only to the admin's `sandbox_purchase_accounts` |
| Input validation | Pydantic v2 strict models, bounds, enums; SQL only via SQLAlchemy parameters |
| Secrets | Env vars only; `.env.example` in git with placeholders; real `.env` blocked by the repo's guard hook; staging and prod read theirs from AWS Secrets Manager at task start (D-1); staging and prod refuse every placeholder secret (a test lists them all) |
| Audit logging | `audit_logs` for every staff write and for sensitive user actions (login from a new device is **not** tracked — not asked for) |
| Secure account deletion | §18 below |
| Transport | HTTPS only, HSTS; TLS at the load balancer. The database always over TLS online (security review M1, 2026-12-27): staging and prod refuse to start unless `DATABASE_URL` has `?ssl=require` (or stronger) or `DATABASE_SSL_ROOT_CERT` is set (then verify-full: the certificate must chain to that CA and name the host; recommended, with Supabase's CA). Every database connection follows the same rule: API, workers, scripts and `alembic/env.py`. **Accepted risk: Redis without TLS (user decision 2026-12-27):** `redis://` to Redis Cloud crosses the internet in plain text (sign-in block keys, rate-limit keys, queued emails with sign-up codes, the Redis password), so someone on the network path could read or change it |
| Timeouts | Database: connect 5 s; `statement_timeout` 5 s for the API, 60 s for jobs, the seed and the restore script, plus asyncpg's `command_timeout` 5 s later; pool 4 + overflow 2 per engine (`DB_POOL_SIZE`, `DB_MAX_OVERFLOW`). Redis: connect and read 2 s, health check after 30 s idle. A slow or dead dependency fails a request quickly instead of piling requests up |
| Cache isolation | `REDIS_URL` and `CACHE_REDIS_URL` may be the same Redis (accepted risk, user decision 2026-12-28; review M4). Then that Redis must not use `allkeys-lru`: use `noeviction` or `volatile-lru`, so sign-in blocks, rate limits and queued jobs are never evicted. A separate cache Redis with `allkeys-lru` stays the better setup |
| Supabase Data API | Closed (review H1, migration `0008`): every `public` table has row-level security with no policies, views are `security_invoker`, and `anon` / `authenticated` have no rights on tables, sequences or functions, now or by default later. Our server never uses that API |
| At rest | Managed DB/storage encryption at rest; private buckets; field-level encryption **Open → D-15** |
| Database rights | The API and workers connect as `workoutiq_app` (rows only, BYPASSRLS; on `audit_logs` SELECT, INSERT, DELETE: the nightly purge deletes rows over 2 years old, and a trigger refuses younger ones; no UPDATE or TRUNCATE; no CREATE). Migrations run as the owner: `workoutiq_owner` on AWS, `postgres` on Supabase (`scripts/db_roles.py create|grant` on AWS, `supabase` on Supabase; README "Least-privilege database login") |

---

## 18. Privacy and data rights (DPDP Act 2023, activity spec §10)

What the plan provides (the legal text itself needs a lawyer; pending.md #18):

| Right / duty | How |
|---|---|
| Notice and consent | `user_consents` stores which privacy-notice version was accepted and when (register checkbox, PLAN.md v0.4). The heart-rate switch (C8) is its own consent: on appends a `heart_rate` row (notice version `HEART_RATE_NOTICE_VERSION`, time), off sets its `withdrawn_at`, in the switch's own transaction. Imports (C9): the phone's OS health permission is the consent. Activity (phase 4b, D-8 option A): the "Save activity to your account" switch is its own consent (`user_consents` kind `activity`, same on/off rules as heart rate), and what the person allowed in the health app is recorded as `connected_health_sources.granted_types`; an activity row of any other type is rejected |
| Access / export | `POST /v1/me/export` builds the whitelisted groups the phone exports (sync_privacy.json `export_whitelist`, `export_fields`, for the groups the server holds), plus server-only items (subscription, activity, progress photos, progress records, heart-rate summaries without their workout, consents, the person's own reports, coach usage), zipped with the photos. Its own format `workoutiq-server-export` (user decision 2026-12-12), every record shape in API.md §16, read in one REPEATABLE READ transaction. An email says it is ready (no link); the app fetches it with a 5-minute link for 24 h (`retention.export_file_hours`). A test checks every field path against the whitelist and that no other person's data appears. Built phase 10 |
| Correction | Profile/goals/settings editable via `/v1/me/*` |
| Erasure | Scoped deletes from the contract (one workout, counting data, imported workouts, heart rate) + coach chats (`DELETE /v1/me/coach-chats`) + activity imported data + account deletion |
| Withdraw consent | Heart-rate switch off → consent marked withdrawn + `DELETE /v1/me/heart-rate`; activity switch off → consent marked withdrawn + day totals, sessions and connections deleted (goals kept); disconnect a health source → `DELETE /v1/health-connections/{id}` (activity spec §7, §10.6–7) |
| Grievance contact | The admin-editable `grievance_contact` setting (D-11, decided 2026-12-12): officer name, email, privacy-notice version (public in `GET /v1/meta/app-config`) and a breach contact (server only). Production refuses to start while it is unset; `python -m app.seed --set grievance_contact '{…}'` sets it before the first start |
| Breach handling | docs/runbooks/breach.md — a **draft for legal review** (who decides, who is told, within what time) |
| Retention | The nightly `purge_expired` (§10) with the `retention` setting (D-9, decided 2026-12-12); audit rows younger than 2 years can't be deleted at all (database trigger). Backups 14 days, weekly dumps 30 days, deleted storage versions 30 days, app logs 30 days searchable then 1 year archive-only (user decision 2026-12-12): host settings in phase 11. The audit table also refuses TRUNCATE (migration 0018); a database role without the owner's rights is phase 11. Inactive accounts are never deleted automatically |
| Children | 18+ only, so no parental consent flow |
| No selling / ads | No health data leaves to third parties except the AI provider for coach messages the person sends (stated in the notice) |
| Data location | India region recommended (D-1) |

**Account deletion** (built phase 10, `app/services/account_deletion.py`): `DELETE /v1/me` (password required
until Google/Apple sign-in exists, then a fresh sign-in; the word `DELETE` typed in the app) → immediately: status
`deleted`, the sign-in ended and its access tokens blocked, login refused, a `deletion_log` row and an audit row
`account.delete`. A store subscription that still renews is named in the answer (`store_subscription`) so the app
tells the person to cancel it in the store (we can't). The last active admin can't delete their own account (409
`last_admin`). The password check is limited to 5 tries a minute per person, a wrong one counts toward the sign-in pause,
and while sign-in is paused even the right password is refused (password change does the same). A running export is
failed (its build keeps no file). The account's address gets the `account_deleted` notice (user decision 2026-12-12;
no data, only the grievance contact's email to write to if it wasn't them). The admin's `users.delete` closes an app
account the same way. Then `purge_account` (§10)
hard-deletes every row with that `user_id` (a test finds every user-id column from the models and checks none
holds it) and every object under `users/{user_id}/` and `exports/{user_id}/`, within minutes; the nightly sweep
retries one that didn't finish. Between closing and the purge (minutes; until the next nightly sweep if the job is lost or storage fails) the rows
still exist but nothing can read them: every token is refused and sign-in fails; the email can sign up again only
once the purge has run. Kept: their reports without the text they wrote or the staff's note about them (user
decision 2026-12-12; `reporter_user_id` NULL),
`audit_logs` rows that mention the user id (no personal data in them) and the `deletion_log` row (user id + dates)
so a backup restore can re-delete (docs/runbooks/restore.md). Backups age out by their own retention (D-9: 14 days,
weekly dumps 30).

**Workout history** (user decision 2026-12-10) is kept until the person deletes it (one workout, counting data)
or deletes the account; there is no automatic expiry.

**Health-data handling:** heart-rate summaries are stored only after the person turns on "Save heart rate to your
account" (default off, sync_privacy.json `hr_sync`; D-16 decided 2026-12-10). While it is off, C6 answers 422
`hr_sync_off`; turning it off deletes every summary in the switch's own transaction (an upload in flight holds a
share lock on the settings row, so it finishes first and is deleted too). Summaries and imported workouts are kept
until the person or the account deletes them; they hold only averages, never samples. Activity data (D-8 option A, phase 4b) is stored only
while "Save activity to your account" is on, only for the types the person allowed, and only as daily totals and
sessions (never raw records; activity spec §10.12 "minimise retention"); kept until the person or the account
deletes it. Heart rate is never part of it (D-16 governs heart rate).

---

## 19. Performance (spec §28)

| Target (p95, server time) | How |
|---|---|
| Catalogue reads < 50 ms | Redis cache per (path, validated parameters, catalogue version, answer format), 1 h TTL; the ETag is a hash of the same, so a 304 needs one primary-key read. The key is built only from the validated filters and page in their fixed field order: unknown query parameters are ignored and can't create entries. Free-text searches (`q=`) aren't cached (they still get an ETag). No `If-None-Match: *`. The cache is its **own Redis** (`CACHE_REDIS_URL`; dev DB 3, tests DB 4): in production a separate instance with `maxmemory` + `allkeys-lru`, so evictions never touch sessions, rate limits or jobs. The cache fails open: if its Redis errors, the body is built from the database and `catalogue_cache_unavailable` is logged (error type only); `Cache-Control: public, max-age=300` (`private` for a premium program body); 304s. Version bumps on every seed change and admin publish. Bodies are stored **gzipped** (compressed once per build, not per request) and sent gzipped to callers with `Accept-Encoding: gzip` (`Vary: Accept-Language, Accept-Encoding`, one ETag for both); only these public reads are compressed, since their bodies hold no secret and echo no input (BREACH) (`app/api/caching.py`, `app/services/catalogue.py`) |
| Sync PUT < 150 ms for 40 sets | One transaction, bulk upsert of sets (`INSERT … ON CONFLICT`), PR/recovery refresh moved to the worker |
| History page < 80 ms | Keyset pagination, index `(user_id, started_at DESC)` |
| Admin lists < 200 ms | Indexed filters; dashboard KPIs precomputed by cron |
| Media | Never through the API; CDN with content-hashed keys; images WebP + thumbnails; video re-encoded to MP4 (≤100 MB, ≤60 s per admin limits); the 3D body ships inside the apps (D-22) |

DB pool: 10 per API replica (asyncpg), `statement_timeout` 5 s for API, 60 s for worker. N+1 avoided with
`selectinload`. A load test (k6 or Locust) in phase 11.

---

## 20. Environments

| | dev | staging | prod |
|---|---|---|---|
| Where | your machine, native Postgres + Redis (D-12 note) | AWS Mumbai, small sizes (`infra/envs/staging`) | AWS Mumbai (`infra/envs/prod`), D-1 |
| Data | seed + test users | seed + test accounts; never real people | real |
| AI / store / email | fakes by default; real sandbox keys optional | sandbox (Play test track, App Store sandbox, test email) | live |
| Docs `/docs`, `/openapi.json` | on | off (phase 1 fix round; `make openapi` builds the file) | off |
| Deploy | `make dev` | auto on merge to `main` | manual approval of a tagged release |

---

## 21. Decisions and open questions in this file

Decided here: FastAPI layout per spec §23 with marked additions · `workoutiq-backend/` folder name · arq · HS256 JWT
with kid rotation · refresh rotation with family reuse detection · cookies + CSRF for admin · owner-only 404 ·
DB-first idempotency + Redis replay · last-write-wins · presigned uploads · one error format with copy keys ·
cursor pagination · English only · `/api` base URL so the Flutter `/v1/...` paths stay as written.

Open (DECISIONS.md, some since decided there): D-1 hosting/region (decided: AWS Mumbai) · D-2 AI provider and limits · D-4 payments · D-5 email provider and copy (SMTP decided) ·
D-6 reset by code or link · D-7 Google/Apple accounts · D-8 activity data level · D-9 retention · D-10 two phones ·
D-11 grievance contact · D-12 local object store · D-13 error tracker (none since 2026-12-18) · D-14 upload limits · D-15 field encryption ·
D-16 heart-rate switch final · D-17 catalogue ids · D-18 user reports from the app · D-19 free vs Premium ·
D-20 code repo and GitHub (decided: own private repo). (D-21 decided: password set on the code screen. D-3 decided: no server push.)
