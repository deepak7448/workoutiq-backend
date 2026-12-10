# Settings: configuration table or code

User rule (2026-12-10): **a product setting lives in the `configuration` table** (DATA_MODEL §14, ARCHITECTURE
§15), so the admin can change it without a deploy. A security or protocol bound stays a code constant. This file
is the audit of every tunable constant in `app/` and the allow-list for the guard test
`tests/unit/test_settings_audit.py`: a module-level assignment with a number in `app/services` or `app/api` that is
not listed below as **code** fails the build. To add a setting, follow the `fitzone-backend` skill
"Configuration keys"; to add a code constant, add its row here with the reason.

Rule of thumb: **config** when a product owner could reasonably change it and changing it can't weaken security
or break parity with the phone; **code** otherwise. Rows marked **ask** are unclear and stay code until the user
decides.

**Phone-relevant settings are public** (user rule 2026-12-10): a setting the phone acts on before calling (the
workout limits, the free plan, the photo limits) is also in the public `GET /v1/meta/app-config`
(`AppConfig`, API.md §20), so the app checks the same numbers the server enforces. Server-only settings (other
daily caps, image sizes, client names) stay private.

## In the configuration table

| Key and field | Default | Range | Was | Reason |
|---|---|---|---|---|
| `limits.workout.*` | 1000 kg / 3600 / 86400 s / 60 / 100 | `limits_ranges.workout` | config since phase 3 | product limit; the schema ceilings stay code (DB CHECKs) |
| `limits.daily.workouts`, `health_uploads`, `new_activity_sessions` | 50 / 500 / 1000 | `limits_ranges.daily` | config since phase 3–4b | product caps per person per 24 h |
| `limits.daily.new_meals` | 200 | 40–400 (2× default, like the other daily caps) | `NEW_MEALS_PER_DAY` in `services/nutrition.py` | product cap per person per 24 h |
| `limits.daily.new_photos` | 20 | 5–40 | new (user decision 2026-12-10) | new progress photos per person per 24 h (429); avatars don't count; public |
| `image_sizes.photo_max_side` | 2048 px | 1024–2048 (D-14 ceiling) | `PHOTO_MAX_SIDE` in `services/uploads.py` | user decision 2026-12-10; new uploads only |
| `image_sizes.thumb_side` | 400 px | 200–800, below `photo_max_side` | `THUMB_SIDE` | same |
| `image_sizes.avatar_side` | 512 px | 256–1024 | `AVATAR_SIDE` | same |
| `image_sizes.webp_quality` | 85 | 60–95 | `WEBP_QUALITY` in `services/file_checks.py` | user decision 2026-12-10: image quality is a product choice; new uploads only |
| `plans.free_routines` | 3 | 1–20 | `FREE_CUSTOM_ROUTINES` in `services/users.py` | D-19 entitlement (product) |
| `plans.free_progress_ranges` | `["week", "month"]` | a list of `week` / `month` / `year`, at least one, no repeats | `FREE_ANALYTICS_WEEKS` (then `plans.free_analytics_weeks`) | user decision 2026-12-10, D-19: the `/v1/progress` ranges the free plan gets; public |
| `uploads.photo_max_mb` | 10 | 1–10 (D-14 ceiling) | `MAX_PHOTO_BYTES` as the only check | product size; `MAX_PHOTO_BYTES` stays the hard ceiling in the schema and the worker; public |
| `uploads.max_photos_total` | 1000 | 100–2000 | new (user decision 2026-12-10) | progress photos kept per person (422 `photo_limit_reached`); avatars don't count; public |
| `coach_enabled`, `form_check_enabled`, `maintenance_message`, `min_app_version`, `client_names` | see DATA_MODEL §14 | rules in `CONFIG_RULES` | config since phase 1–3 | product |

The ranges marked here for `new_meals`, `plans.free_routines` and `uploads.photo_max_mb`'s floor are proposals (the
user set the `image_sizes`, `new_photos` and `max_photos_total` ranges); see "Ask the user" below.

## Code constants (`app/services`, `app/api`; checked by the guard test)

| Name | Where | Kind | Reason |
|---|---|---|---|
| `MAX_AGE_S` | `app/api/caching.py` | code | HTTP cache header for public catalogue reads (protocol) |
| `sync_limit` | `app/api/deps.py` | code | rate limit protecting the server (120/min) |
| `admin_limit` | `app/api/deps.py` | code | rate limit protecting the server (120/min) |
| `personal_reads` | `app/api/deps.py` | code | rate limit protecting the server (300/min) |
| `photo_limit` | `app/api/deps.py` | code | rate limit protecting storage (20 upload starts/h) |
| `REPLAY_TTL_S` | `app/api/idempotency.py` | code | idempotency protocol (ARCHITECTURE §8) |
| `LOCK_TIMEOUT_S` | `app/api/idempotency.py` | code | idempotency protocol |
| `WAIT_S` | `app/api/idempotency.py` | code | idempotency protocol |
| `MAX_JSON_BODY_BYTES` | `app/api/v1/__init__.py` | code | request size bound (413) |
| `SYNC_MAX_BODY_BYTES` | `app/api/v1/workouts.py` | code | request size bound for the sync batch (413) |
| `read_limit` | `app/api/v1/activity.py` | code | rate limit protecting the server |
| `read_limit` | `app/api/v1/heart_rate.py` | code | rate limit protecting the server |
| `read_limit` | `app/api/v1/imports.py` | code | rate limit protecting the server |
| `read_limit` | `app/api/v1/workouts.py` | code | rate limit protecting the server |
| `router` | `app/api/v1/anatomy.py` | code | the catalogue rate limit (300/min) on the router |
| `router` | `app/api/v1/equipment.py` | code | the catalogue rate limit on the router |
| `router` | `app/api/v1/exercises.py` | code | the catalogue rate limit on the router |
| `router` | `app/api/v1/muscles.py` | code | the catalogue rate limit on the router |
| `router` | `app/api/v1/nutrition.py` | code | the catalogue rate limit on the router |
| `router` | `app/api/v1/programs.py` | code | the catalogue rate limit on the router |
| `router` | `app/api/v1/users.py` | code | the `me` rate limit on the router |
| `LOGIN_PER_IP_AND_EMAIL` | `app/services/auth.py` | code | security: sign-in rate limit |
| `LOGIN_PER_IP` | `app/services/auth.py` | code | security: sign-in rate limit |
| `FAILURES_PER_IP_AND_EMAIL` | `app/services/auth.py` | code | security: wrong-password limit |
| `FAILURES_PER_EMAIL` | `app/services/auth.py` | code | security: wrong-password limit |
| `LOGIN_PAUSE_S` | `app/services/auth.py` | code | security: pause after too many failures |
| `REFRESH_GRACE_S` | `app/services/auth.py` | code | security: refresh-token rotation grace (ARCHITECTURE §6.2) |
| `ACCOUNT_PER_IP` | `app/services/auth.py` | code | security: register / forgot rate limit |
| `VERIFY_PER_IP` | `app/services/auth.py` | code | security: code-check rate limit |
| `VERIFY_PER_EMAIL` | `app/services/auth.py` | code | security: code-check rate limit |
| `VERIFY_PER_EMAIL_PER_DAY` | `app/services/auth.py` | code | security: code-check rate limit |
| `CACHE_TTL_S` | `app/services/catalogue.py` | code | infrastructure: response cache lifetime |
| `SNIFF_BYTES` | `app/services/file_checks.py` | code | upload pipeline: how much libmagic reads |
| `MAX_PIXELS` | `app/services/file_checks.py` | code | security: decompression-bomb limit |
| `MAX_PADDING_BYTES` | `app/services/file_checks.py` | code | security: trailing-data check |
| `EXIF_IFDS` | `app/services/file_checks.py` | code | format constant (EXIF tag numbers) |
| `EXIF_XP_TAGS` | `app/services/file_checks.py` | code | format constant (Windows XP* tag numbers, UTF-16 text) |
| `EXIF_USER_COMMENT` | `app/services/file_checks.py` | code | format constant (EXIF tag number) |
| `CHECKS_AT_ONCE` | `app/services/file_checks.py` | code | infrastructure: decoded images held at once per worker (memory, ARCHITECTURE §11a) |
| `WHITE` | `app/services/file_checks.py` | code | the colour transparent images are laid on (not a setting) |
| `CACHE_TTL_S` | `app/services/meta.py` | code | infrastructure: how often settings are re-read |
| `MAX_ENTRY_GRAMS` | `app/services/nutrition.py` | code | parsing bound (DB CHECK) |
| `MAX_MEAL_DAYS` | `app/services/nutrition.py` | code | query bound (one read) |
| `MAX_WATER_DAYS` | `app/services/nutrition.py` | code | query bound (one read) |
| `CODE_TTL` | `app/services/otp.py` | code | security: sign-up / reset code lifetime (user OTP rules) |
| `MAX_ATTEMPTS` | `app/services/otp.py` | code | security: wrong-code attempts |
| `RESEND_COOLDOWN_S` | `app/services/otp.py` | code (ask) | security against email abuse; the phone shows it too |
| `SENDS_PER_EMAIL_PER_HOUR` | `app/services/otp.py` | code | security: email sends |
| `SENDS_PER_IP_PER_HOUR` | `app/services/otp.py` | code | security: email sends |
| `NO_HINT_MIN_RESPONSE_S` | `app/services/otp.py` | code | security: timing floor (no account hint) |
| `RANGE_WEEKS` | `app/services/progress.py` | code | protocol: what `range=week|month|year` means |
| `WEIGHT_CHANGE_GAP` | `app/services/progress.py` | code (ask) | phone parity (`progress_math.dart`) |
| `CONSISTENCY_WEEKS` | `app/services/progress.py` | code (ask) | phone parity (`progress_math.dart`) |
| `REVISION_TTL_S` | `app/services/progress.py` | code | infrastructure: Redis key lifetime |
| `DAY_S` | `app/services/rate_limit.py` | code | unit (seconds in a day) |
| `SEVERITY` | `app/services/recovery.py` | code | ordering of statuses, not a tunable |
| `PUT_LINK_TTL_S` | `app/services/uploads.py` | code | security: presigned PUT lifetime |
| `UPLOAD_TTL` | `app/services/uploads.py` | code | security: how long an upload may wait for its PUT |
| `LAST_ACTIVE_EVERY` | `app/services/users.py` | code | infrastructure: write throttle for `last_active_at` |
| `PHOTO_LINK_TTL_S` | `app/services/users.py` | code | security: presigned GET lifetime (ARCHITECTURE §11) |

Rate limits written inline as `rate_limit(bucket, limit, window_s)` arguments are code (they protect the server,
not a product choice). The guard test doesn't read call arguments, so every one is stated here: `catalogue`
300/min (every catalogue router), `public` 300/min (`/v1/meta/*`), `me` 300/min, `reads` 300/min,
`activity` / `heart_rate` / `imports` / `workouts` reads 300/min each, `sync` 120/min, `admin` 120/min,
`photos` 20/h (upload starts, photos and avatar together), `password_change` 5/min, and `sync_day`
(`limits.daily.workouts`, the configured cap). A new `rate_limit(...)` call adds its numbers to this list.

## Code constants elsewhere in `app/` (audited, not under the guard)

| Name | Where | Reason |
|---|---|---|
| `MAX_KG`, `MAX_REPS`, `MAX_DURATION_S`, `MAX_EXERCISES`, `MAX_SETS_PER_EXERCISE`, `MAX_FUTURE`, `MAX_FLAT_SETS` | `app/schemas/workouts.py` | parsing ceilings = DB CHECKs; the product limits are `limits.workout` |
| `DAY_MAX`, `GOAL_MAX`, `MAX_SENT_VALUE`, `MAX_DAYS`, `MAX_SESSIONS`, `MAX_GRANTED_TYPES`, `MAX_FUTURE_DAYS`, `UNITS` | `app/schemas/activity.py` | plausibility and parsing bounds (above any real day, below a bug); DB CHECKs |
| `MAX_PHOTO_BYTES`, `MB` | `app/schemas/uploads.py` | hard ceiling (D-14); `uploads.photo_max_mb` lowers it |
| `PASSWORD_MIN`, `PASSWORD_MAX` | `app/schemas/auth.py` | security; the minimum matches the app |
| `ADULT_AGE` | `app/schemas/me.py` | legal (18+) |
| `MAX_DEVICE_NAME`, `MAX_HEART_RATE_REF` | `app/schemas/imports.py` | protocol bounds (D-16: Bluetooth's 248) |
| `KEY_MAX_LENGTH`; `Field`/`StringConstraints` limits in `app/schemas/*` (names, heights, weights, tape, text lengths) | `app/schemas/` | parsing bounds and DB CHECKs |
| `DEFAULT_LIMIT`, `CATALOGUE_MAX_LIMIT`, `PERSONAL_MAX_LIMIT`, `CURSOR_MAX_LENGTH` | `app/core/pagination.py` | page sizes (protocol and load) |
| `EARLIEST`, `LATEST`, `MAX_OFFSET` | `app/core/instants.py` | timezone and date bounds |
| `OUTAGE_RETRY_AFTER_S` | `app/core/errors.py` | protocol (`Retry-After`) |
| `MIN_SECRET_BYTES` | `app/core/config.py` | security |
| `MAX_APP_VERSION_CHARS` | `app/middleware/access_log.py` | log bound |
| `CHECK_TIMEOUT_S` | `app/main.py` | readiness probe |
| `SETS_PER_STATEMENT` | `app/repositories/workouts.py` | Postgres bind-parameter limit |
| `SEARCH_MIN_SIMILARITY`, `SIMILAR_EXERCISES` | `app/repositories/catalogue.py` | code (ask): search tuning and how many similar exercises are shown |
| `EMAIL_MAX_TRIES`, `RETRY_DELAY_S` | `app/worker/main.py` | infrastructure (retries) |
| `UPLOAD_MAX_TRIES`, `RETRY_STEP_S` | `app/worker/jobs/uploads.py` | infrastructure (upload check retries, then `upload_failed`) |
| JWT lifetimes (`ACCESS_TOKEN_TTL_S`, `REFRESH_TOKEN_TTL_DAYS`) | env (`app/core/config.py`) | security, per deploy |

Recovery and personal-record rules (thresholds, role weights, valid reps for the e1RM) are not constants: they are
read from `fitzone-design/data/progress.json`, which the phone reads too. That file keeps the two in step; moving
them into the table would let the server drift from the phone.

## Ask the user

- `RESEND_COOLDOWN_S` (60 s): the phone shows the countdown (demo.json `resend_cooldown_s`), but it also limits
  email abuse, and the OTP numbers were your security decision. Kept in code.
- `CONSISTENCY_WEEKS` (8) and `WEIGHT_CHANGE_GAP` (28 days): product-ish, but `progress_math.dart` has the same
  numbers. Config only works if the phone reads them from `/v1/meta/app-config`; until then, code keeps parity.
- `SIMILAR_EXERCISES` (6) and `SEARCH_MIN_SIMILARITY` (0.4): product tuning of catalogue answers that are cached
  for an hour per catalogue version; config would also need the cache key to follow the setting.
- The proposed ranges for `limits.daily.new_meals` (40–400), `plans.free_routines` (1–20) and the
  `uploads.photo_max_mb` floor (1).
