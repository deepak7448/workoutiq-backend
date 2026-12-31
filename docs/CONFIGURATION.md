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
| `limits.daily.workouts`, `health_uploads`, `new_activity_sessions` | 100 / 500 / 1000 | `limits_ranges.daily` | config since phase 3–4b | product caps per person per 24 h |
| `limits.daily.new_meals` | 200 | 40–400 (2× default, like the other daily caps) | `NEW_MEALS_PER_DAY` in `services/nutrition.py` | product cap per person per 24 h |
| `limits.daily.new_photos` | 20 | 5–40 | new (user decision 2026-12-10) | new progress photos per person per 24 h (429); avatars don't count; public |
| `image_sizes.photo_max_side` | 2048 px | 1024–2048 (D-14 ceiling) | `PHOTO_MAX_SIDE` in `services/uploads.py` | user decision 2026-12-10; new uploads only |
| `image_sizes.thumb_side` | 400 px | 200–800, below `photo_max_side` | `THUMB_SIDE` | same |
| `image_sizes.avatar_side` | 512 px | 256–1024 | `AVATAR_SIDE` | same |
| `image_sizes.webp_quality` | 85 | 60–95 | `WEBP_QUALITY` in `services/file_checks.py` | user decision 2026-12-10: image quality is a product choice; new uploads only |
| `plans.limits_enabled` | `false` | `true` / `false` | new (user decision 2026-12-16, D-24) | whether the free plan's limits apply: premium programs, `free_routines`, `free_progress_ranges` and the strength series. Off until people can buy Premium. The AI coach is Premium either way; public |
| `plans.free_routines` | 3 | 1–20 | `FREE_CUSTOM_ROUTINES` in `services/users.py` | D-19 entitlement (product) |
| `plans.free_progress_ranges` | `["week", "month"]` | a list of `week` / `month` / `year`, at least one, no repeats | `FREE_ANALYTICS_WEEKS` (then `plans.free_analytics_weeks`) | user decision 2026-12-10, D-19: the `/v1/progress` ranges the free plan gets; public |
| `uploads.photo_max_mb` | 5 (user 2026-12-20; was 10) | 1–5 (D-14 ceiling; a saved 10 counts as 5) | `MAX_PHOTO_BYTES` as the only check | product size; `MAX_PHOTO_BYTES` stays the hard ceiling in the schema and the worker; public |
| `uploads.max_photos_total` | 1000 | 100–2000 | new (user decision 2026-12-10) | progress photos kept per person (422 `photo_limit_reached`); avatars don't count; public |
| `uploads.image_max_mb` | 5 | 1–5 (D-14 ceiling) | new (D-14, user decision 2026-12-11) | admin exercise image size; only lowered; admin `lookups.uploadLimits`, not public |
| `uploads.image_min_px` | 600 | 600–1200 (D-14 floor) | new (D-14) | admin exercise image: the shorter side at least this; only raised (stricter) |
| `uploads.video_max_mb` | 100 | 10–100 (D-14 ceiling) | new (D-14) | admin exercise video size; only lowered |
| `uploads.video_max_s` | 60 | 10–60 (D-14 ceiling) | new (D-14) | admin exercise video length (rounded seconds); only lowered |
| `coach.daily_messages` | 30 | 1–100 | new (DECISIONS D-2, 2026-12-11) | model answers per Premium person per UTC day (429 `coach_daily_limit`); fixed safety replies don't count |
| `coach.fixed_replies_per_day` | 50 | 10–200 | new (user decision D, 2026-12-11) | fixed replies (self_harm, red_flag, safety) stored per person per UTC day; past it they still stream but aren't saved. Fixed replies have no per-minute limit (never 429), so this is their only bound |
| `coach.max_output_tokens` | 800 | 200–2000 | new (D-2) | the longest answer (the provider's `max_tokens`) |
| `coach.monthly_budget_inr` | 5000 | 100–50,000 | new (D-2) | everyone's coach spend per UTC month; at it, 503 `coach_quota_reached` |
| `coach.price_per_mtok_in_inr`, `coach.price_per_mtok_out_inr` | 60 / 80 (**placeholders: set them from the provider's price list for `AI_MODEL`**) | 1–5000 | new (user request 2026-12-11) | rupees per million input / output tokens; each answer's cost (saved in `coach_usage_daily.cost_inr` and `coach_spend_monthly` at the prices of the day) counts against the budget |
| `own_items.max_foods`, `own_items.max_exercises` | 200 / 100 | 10–1000 / 10–500 | new (2026-12-24) | own foods and exercises kept per person (422 `too_large` on `foods` / `exercises`); product setting, server-only, admin-editable (2026-12-24). Lowering it deletes nothing: people over it keep and can edit theirs, only new ones are refused |
| `sandbox_purchase_accounts` | `[]` | user ids (lowercase, hyphens), at most `sandbox_purchase_accounts_max` 50, no repeats | new (user decision 2026-12-11) | on the live server (ENV=prod) only these accounts get Premium from a store test (sandbox) purchase, e.g. the App Review account; dev and staging: everyone. A bad saved value counts for no one. Server-only |
| `coach_enabled`, `form_check_enabled`, `maintenance_message`, `min_app_version`, `client_names` | see DATA_MODEL §14 | rules in `CONFIG_RULES` | config since phase 1–3 | product |
| `retention.audit_log_months` | 24 | 24–120 (the database refuses to delete a row younger than 2 years, migration `0017`) | new (DECISIONS D-9, user decision 2026-12-12) | how long staff actions stay in `audit_logs`; the nightly `purge_expired` deletes older rows. Server-only |
| `retention.store_events_months` | 24 | 12–120 | new (D-9) | how long store webhook notifications (`subscription_events`) are kept. Server-only |
| `retention.export_file_hours` | 24 | 1–24 (the bucket's 1-day `exports/` rule deletes the file anyway) | `24 h` in API.md §16 | how long a data export can be downloaded. Server-only |
| `retention.export_row_days` | 30 | 7–365 | DATA_MODEL §16 | how long an export's row (its status) stays after that |
| `retention.staging_upload_hours` | 24 | 1–24 (the bucket's 1-day `staging/` rule) | DATA_MODEL §16 | how long upload rows (any status) and their staging files stay after their 1-hour PUT window |
| `retention.refresh_token_days` | 7 | 1–30 | DATA_MODEL §16 | how long an ended sign-in's row stays after its end |
| `retention.email_code_days` | 1 | 1–30 | DATA_MODEL §16 | how long an expired sign-up / reset code's row stays |
| `grievance_contact` | `null` (not set) | `{officer_name 1–80 chars, one line; email; privacy_notice_version 1–20 chars; breach_contact_email}`; once set it can be changed, not cleared | was `str \| null`, not editable (D-11 open) | DECISIONS D-11 (decided 2026-12-12): who answers privacy requests (public in `/v1/meta/app-config`, without the breach contact). **Production refuses to start while it is null**; set it first with `uv run python -m app.seed --set grievance_contact '{…}'` (checked like the admin's edit, audited as `system`) |

The `retention` defaults are the user's (D-9, 2026-12-12); the ranges are proposals. Backups (14 days, weekly
dumps 30), deleted storage versions (30 days) and app logs (30 days) are the host's settings (phase 11), not keys.

The `coach` ranges are proposals (the ceilings bound what a misused admin session could spend: 100 answers a day,
2,000 tokens each, ₹50,000 a month); the user set the three defaults (D-2). The coach settings are server-only:
the phone reads its own count and cap from `GET /v1/ai-coach/usage`.

The ranges marked here for `new_meals`, `plans.free_routines`, `uploads.photo_max_mb`'s floor and the floors of the
four admin upload limits (`image_max_mb` 1, `image_min_px` top 1200, `video_max_mb` 10, `video_max_s` 10)
are proposals (the
user set the `image_sizes`, `new_photos` and `max_photos_total` ranges); see "Ask the user" below.

## Code constants (`app/services`, `app/api`; checked by the guard test)

| Name | Where | Kind | Reason |
|---|---|---|---|
| `MAX_AGE_S` | `app/api/caching.py` | code | HTTP cache header for public catalogue reads (protocol) |
| `sync_limit` | `app/api/deps.py` | code | rate limit protecting the server (120/min) |
| `admin_limit` | `app/api/deps.py` | code | rate limit protecting the server (120/min) |
| `personal_reads` | `app/api/deps.py` | code | rate limit protecting the server (300/min) |
| `MAX_ROUTINES` | `app/services/routines.py` | code | abuse bound: 200 custom routines per person while `plans.limits_enabled` is off (422) |
| `PURCHASE_CHECKS_PER_HOUR` | `app/api/deps.py` | code | rate limit protecting the stores' API quotas: 30 purchase checks/h per person (verify counts one, restore one per distinct proof) |
| `purchase_limit` | `app/api/deps.py` | code | the verify route's use of `PURCHASE_CHECKS_PER_HOUR` (window 1 h) |
| `IMPORTS_PER_HOUR` | `app/api/v1/admin_catalogue.py` | code | rate limit protecting the server: 20 exercise CSV import previews an hour per staff member (each reads and checks a whole file; ARCHITECTURE §9 admin uploads) |
| `MAX_ROWS` | `app/services/admin/exercise_csv.py` | code | one request's work: an exercises CSV export or import holds at most 1,000 rows (one bound both ways, so any export imports back; 1,000 new exercises take about 4 s to preview and 4 s to apply, measured 2026-12-25 after the security fixes; only apply holds the exercises lock) |
| `MAX_FILE_BYTES` | `app/services/admin/exercise_csv.py` | code | upload bound: an import file is at most 4 MB (the catalogue's 277 exercises export to about 0.3 MB) |
| `PREVIEW_TTL` | `app/services/admin/exercise_csv.py` | code | protocol: an import preview can be applied for 15 minutes |
| `SHOWN_CHARACTERS` | `app/services/admin/exercise_csv.py` | code | response bound: a preview row echoes at most 120 characters of a cell's id and name (a cell can hold 128 KB) |
| `LOCK_TIMEOUT` | `app/services/admin/exercise_csv.py` | code | protocol: an import waits at most 5 s for exercises someone else is saving (preview 503, apply 409 `import_outdated`) instead of hanging |
| `HITS_PER_TYPE` | `app/services/admin/top_bar.py` | code | UI shape: the top bar's search shows 5 hits per type |
| `NOTIFICATION_DAYS` | `app/services/admin/top_bar.py` | code | the bell covers 30 days (bounds the query; older items are dealt with on the lists) |
| `REPORTS_PER_DAY` | `app/services/admin/people.py` | code | rate limit bounding spam the support team reads: 20 saved reports in any 24 h per person (replays and refused reports don't count; fix round 2026-12-11) |
| `RECENT_EVENTS` | `app/services/admin/people.py` | code | UI shape: a user page's Recent activity shows the 10 latest account events (protocol with the admin) |
| `ActivityDays` | `app/schemas/admin.py` | code | a user page's chart: 7, 14 (default) or 30 days; a person's daily counts beyond a month aren't needed (review 2026-12-25; another value is 422) |
| `DashboardDays` | `app/schemas/admin.py` | code | the dashboard's ranges, 7, 14 (default), 30 or 90 days: the admin's range picker (protocol with the admin; another value is 422) |
| `RECENT_AUDIT_ROWS` | `app/services/admin/overview.py` | code | the dashboard's 6 latest audit entries, the admin's card size (protocol with the admin) |
| `EXERCISE_NAME_MAX` | `app/services/admin/content.py` | code | protocol with the admin: its exercise-name rule (60 characters, content.ts) |
| `KEY_MAX` | `app/services/admin/content.py` | code | protocol: new catalogue ids stay inside the key pattern's 64 characters |
| `MACRO_MAX` | `app/services/admin/content.py` | code | protocol with the admin: food values per 100 g (content.ts validateFood); physical bounds |
| `PORTION_GRAMS` | `app/services/admin/content.py` | code | protocol with the admin: a serving 1-1000 g (content.ts) |
| `REPS_MAX` | `app/services/admin/content.py` | code | protocol with the admin: program reps text length (content.ts validateProgram) |
| `REST_RANGE` | `app/services/admin/content.py` | code | protocol with the admin: rest 0-600 s (content.ts validateProgram) |
| `SECONDS_PER_SET` | `app/services/admin/content.py` | code | protocol with the admin: the routine-minutes estimate the admin shows (content.ts estMinutes) |
| `SETS_RANGE` | `app/services/admin/content.py` | code | protocol with the admin: sets 1-10 (content.ts validateProgram) |
| `WEEKS_RANGE` | `app/services/admin/content.py` | code | protocol with the admin: weeks 1-52 (content.ts validateProgram) |
| `REFUSED_WEBHOOKS_PER_MIN` | `app/api/deps.py` | code | security: 60 refused (401) store webhook calls/min per IP; then Google's hook answers 429 only to refused calls (a genuine push is never refused: shared addresses), Apple's to every call from that address |
| `REPLAY_TTL_S` | `app/api/idempotency.py` | code | idempotency protocol (ARCHITECTURE §8) |
| `CLAIM_TTL_S` | `app/api/idempotency.py` | code | idempotency protocol: a coach chat's key while its answer runs (5 min, longer than two tries of the AI client's 60 s timeout); a server dying mid-answer frees the key by then |
| `LOCK_TIMEOUT_S` | `app/api/idempotency.py` | code | idempotency protocol |
| `WAIT_S` | `app/api/idempotency.py` | code | idempotency protocol |
| `MAX_JSON_BODY_BYTES` | `app/api/v1/__init__.py` | code | request size bound (413) |
| `SYNC_MAX_BODY_BYTES` | `app/api/v1/workouts.py` | code | request size bound for the sync batch (413) |
| `read_limit` | `app/api/v1/activity.py` | code | rate limit protecting the server |
| `read_limit` | `app/api/v1/heart_rate.py` | code | rate limit protecting the server |
| `read_limit` | `app/api/v1/imports.py` | code | rate limit protecting the server |
| `read_limit` | `app/api/v1/workouts.py` | code | rate limit protecting the server |
| `full_read_limit` | `app/api/v1/workouts.py` | code | rate limit protecting the server: 60/min for reads of whole workouts, which are heavy to build |
| `router` | `app/api/v1/catalog.py` | code | the catalogue rate limit (300/min) on the router |
| `router` | `app/api/v1/equipment.py` | code | the catalogue rate limit on the router |
| `router` | `app/api/v1/exercises.py` | code | the catalogue rate limit on the router |
| `router` | `app/api/v1/muscles.py` | code | the catalogue rate limit on the router |
| `router` | `app/api/v1/nutrition.py` | code | the catalogue rate limit on the router |
| `router` | `app/api/v1/programs.py` | code | the catalogue rate limit on the router |
| `router` | `app/api/v1/users.py` | code | the `me` rate limit on the router |
| `LOGIN_PER_IP_AND_EMAIL` | `app/services/auth.py` | code | security: sign-in rate limit |
| `LOGIN_PER_IP` | `app/services/auth.py` | code | security: sign-in rate limit |
| `STEP_TTL_S` | `app/services/google_sign_in.py` | code | security: how long each step of Google sign-in stays open (10 min) |
| `FAILURES_PER_IP_AND_EMAIL` | `app/services/auth.py` | code | security: wrong-password limit |
| `FAILURES_PER_EMAIL` | `app/services/auth.py` | code | security: wrong-password limit |
| `LOGIN_PAUSE_S` | `app/services/auth.py` | code | security: pause after too many failures |
| `REFRESH_GRACE_S` | `app/services/auth.py` | code | security: refresh-token rotation grace (ARCHITECTURE §6.2) |
| `ACCOUNT_PER_IP` | `app/services/auth.py` | code | security: register / forgot rate limit |
| `VERIFY_PER_IP` | `app/services/auth.py` | code | security: code-check rate limit |
| `VERIFY_PER_EMAIL` | `app/services/auth.py` | code | security: code-check rate limit |
| `VERIFY_PER_EMAIL_PER_DAY` | `app/services/auth.py` | code | security: code-check rate limit |
| `BODY_FORMAT` | `app/services/catalogue.py` | code | protocol: part of the catalogue ETags, raised when an answer gains or loses a field (4 since the snapshot's `media` names videos, 2026-12-29) |
| `CACHE_TTL_S` | `app/services/catalogue.py` | code | infrastructure: response cache lifetime |
| `VIDEO_LINK_TTL_S` | `app/services/catalogue.py` | code | security: presigned GET lifetime behind `GET /v1/exercises/{exercise_id}/video` (15 min, so a player still fetching the clip isn't cut off) |
| `VIDEO_REDIRECT_MAX_AGE_S` | `app/services/catalogue.py` | code | protocol: HTTP cache header on that redirect, shorter than the link it names |
| `SNIFF_BYTES` | `app/services/file_checks.py` | code | upload pipeline: how much the type sniffer reads |
| `MAX_PIXELS` | `app/services/file_checks.py` | code | security: decompression-bomb limit |
| `WHOLE_MAX_PIXELS` | `app/services/file_checks.py` | code | security: the limit for a PNG or WebP, which is decoded whole (memory) |
| `MAX_JPEG_SCANS` | `app/services/file_checks.py` | code | security: a JPEG with thousands of scans would block the checks (ARCHITECTURE §11a) |
| `JPEG_FRAMES` | `app/services/file_checks.py` | code | protocol: the JPEG start-of-frame markers |
| `JPEG_BASELINE` | `app/services/file_checks.py` | code | protocol: only a baseline JPEG with one scan is decoded already scaled down |
| `HISTORY_MESSAGES` | `app/services/coach/service.py` | code (ask) | earlier model messages sent with a follow-up (6 = 3 questions and answers); it bounds each answer's input tokens, i.e. the cost |
| `MAX_CONTENT_CHARS` | `app/services/coach/service.py` | code | DB CHECK on `coach_messages.content` |
| `TITLE_CHARS` | `app/services/coach/service.py` | code | DB CHECK on `coach_conversations.title` |
| `TOKENS_PER_PRICE` | `app/services/coach/service.py` | code | unit (prices are per million tokens) |
| `CONTEXT_WINDOW` | `app/services/coach/context.py` | code | ARCHITECTURE §16: the coach's context covers the last 4 weeks |
| `CHAT_PER_MINUTE` | `app/services/coach/service.py` | code | rate limit protecting the server and the AI bill (10 model answers / min, ARCHITECTURE §9); applied after the fixed-reply check so an emergency reply is never 429 |
| `MAX_PADDING_BYTES` | `app/services/file_checks.py` | code | security: trailing-data check |
| `EXIF_IFDS` | `app/services/file_checks.py` | code | format constant (EXIF tag numbers) |
| `EXIF_XP_TAGS` | `app/services/file_checks.py` | code | format constant (Windows XP* tag numbers, UTF-16 text) |
| `EXIF_USER_COMMENT` | `app/services/file_checks.py` | code | format constant (EXIF tag number) |
| `CHECK_THREAD` | `app/services/file_checks.py` | code | infrastructure: one image decoded at a time per process (memory, ARCHITECTURE §11a) |
| `IMAGE_READ_TIMEOUT_S` | `app/services/image_body.py` | code | security: how long a phone may take to send an image |
| `BUSY_RETRY_AFTER_S` | `app/services/image_body.py` | code | infrastructure: `Retry-After` when no place is free |
| `IMAGES_AT_ONCE` | `app/services/image_body.py` | code | infrastructure: images held in memory at once per process |
| `IMAGES_PER_PERSON` | `app/services/image_body.py` | code | security: of these, one person's at most |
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
| `PLAY_REVOKED` | `app/services/subscriptions.py` | code | protocol: Google's SUBSCRIPTION_REVOKED notification type |
| `PLAY_SUBSCRIPTION_PRODUCT` | `app/services/subscriptions.py` | code | protocol: Google's product type for a subscription (voided purchases) |
| `RECHECK_AHEAD` | `app/services/subscriptions.py` | code | infrastructure: the hourly reconcile asks the App Store again about rows whose period ends within a day; the store, not us, decides access |
| `RECHECK_BEHIND` | `app/services/subscriptions.py` | code | infrastructure: … or ended within the last 60 days (Apple's billing retry) |
| `RECHECK_EVERY` | `app/services/subscriptions.py` | code | infrastructure: … and weren't checked in the last hour |
| `RECHECK_BATCH` | `app/services/subscriptions.py` | code | infrastructure: 50 rows a run, so a run (≤10 s per store call) ends within the job's 10 min timeout (`RECONCILE_TIMEOUT_S`, app/worker/main.py) |
| `LAPSED_AFTER` | `app/services/subscriptions.py` | code | infrastructure: a Google row this long past its period with no notification is labelled expired (its access already ended with the period) |
| `PHOTO_STARTS_PER_HOUR` | `app/services/uploads.py` | code | rate limit protecting storage: 20 new photo uploads/h, progress photos and avatar together; starting the same photo again doesn't count (sending its file again does: each is a check) |
| `PUT_LINK_TTL_S` | `app/services/uploads.py` | code | security: presigned PUT lifetime |
| `UPLOAD_TTL` | `app/services/uploads.py` | code | security: how long an upload may wait for its PUT |
| `MAX_PIXELS` | `app/services/video.py` | code | security: largest video frame accepted (4K), a decode bound |
| `MAX_SIDE` | `app/services/video.py` | code | infrastructure: stored videos are at most 1920 px on the longer side (phone delivery, encode time) |
| `PROBE_TIMEOUT_S` | `app/services/video.py` | code | security: ffprobe time limit (30 s) |
| `ENCODE_TIMEOUT_S` | `app/services/video.py` | code | security: ffmpeg time limit (300 s); the video worker's job timeout (`VIDEO_JOB_TIMEOUT_S`) is above probe + encode |
| `MAX_STDOUT_BYTES` | `app/services/video.py` | code | security: ffprobe / ffmpeg output cap (1 MB); more is `file_unreadable` and the process is killed |
| `READ_BYTES` | `app/services/video.py` | code | infrastructure: the output is read 64 KB at a time |
| `THREADS` | `app/services/video.py` | code | infrastructure: ffmpeg decode and encode threads (CPU cap) |
| `ADDRESS_SPACE_BYTES` | `app/services/video.py` | code | security: ffmpeg memory cap via prlimit (1.5 GiB; measured: 4K needs ~580 MB RSS, 1 GiB of address space is too little) |
| `EBML_TOP_LEVEL` | `app/services/video.py` | code | security: WebM top-level allow-list (EBML header, Segment; no Void) |
| `LAST_ACTIVE_EVERY` | `app/services/users.py` | code | infrastructure: write throttle for `last_active_at` |
| `PHOTO_LINK_TTL_S` | `app/services/users.py` | code | security: presigned GET lifetime (ARCHITECTURE §11); data export links too |
| `EXPORTS_PER_DAY` | `app/services/export.py` | code | rate limit bounding the work of an export (every row and photo of the person read and zipped): 3 started in any 24 h per person (429); a 409 or a replay doesn't count |
| `LOST_EXPORT_HOURS` | `app/services/export.py` | code | infrastructure: a running export older than 1 h lost its job (a live one ends within 3 tries of 15 min plus 90 s of waits; a unit test checks it); the next request and the nightly sweep mark it `failed` (fix round 2, 2026-12-12: one threshold for both) |
| `PURGE_BATCH` | `app/services/retention.py` | code | infrastructure: rows per retention statement (1000), so each transaction and lock stays short |
| `STUCK_UPLOAD_HOURS` | `app/services/retention.py` | code | infrastructure (staff session review R3, 2026-12-23): an upload still `pending` 1 h after it was queued lost its check (a video check ends within about 20 min with its 3 tries); the nightly sweep rejects it with `upload_failed`, like the worker's own give-up, so the admin shows "upload again" |
| `PURGE_RETRY_AFTER` | `app/services/retention.py` | code | infrastructure: the nightly sweep re-runs only account purges requested over an hour ago (the queued job runs at once) |
| `PURGES_PER_RUN` | `app/services/retention.py` | code | infrastructure: unfinished account purges re-run per night (100) |
| `ORPHAN_HEART_RATE_DAYS` | `app/services/retention.py` | code | privacy bound accepted in the security review (L2, 2026-12-10): a `workout` heart-rate summary whose workout hasn't arrived within 30 days is removed by the nightly purge (phase 11); data with no purpose, not a product choice |
| `ORPHAN_HEART_RATE_WINDOW_DAYS` | `app/services/retention.py` | code | performance bound (phase 11 review S3): the orphan sweep looks only at summaries 30–37 days old, so a night's work doesn't grow with every summary ever kept; 7 days covers a missed week of nightly purges |

Rate limits written inline as `rate_limit(bucket, limit, window_s)` arguments are code (they protect the server,
not a product choice). The guard test doesn't read call arguments, so every one is stated here: `catalogue`
300/min (every catalogue router), `public` 300/min (`/v1/meta/*`), `me` 300/min, `reads` 300/min,
`activity` / `heart_rate` / `imports` / `workouts` reads 300/min each, `sync` 120/min, `admin` 120/min,
`photos` 20/h (`PHOTO_STARTS_PER_HOUR`), `exports` 3 per 24 h (`EXPORTS_PER_DAY`), `purchases` 30/h (subscription verify one, restore one per
distinct proof), `webhooks_refused` 60 refused calls/min per IP (store webhooks), `public` 300/min also on `/v1/subscriptions/plans`, `coach` 10/min (model answers; fixed replies have no per-minute limit, only `coach.fixed_replies_per_day`), `password_change` 5/min, `account_delete` 5/min per person (`DELETE /v1/me`, a password check like password change), and `sync_day`
(`limits.daily.workouts`, the configured cap). A new `rate_limit(...)` call adds its numbers to this list.

## Code constants elsewhere in `app/` (audited, not under the guard)

| Name | Where | Reason |
|---|---|---|
| `MAX_KG`, `MAX_REPS`, `MAX_DURATION_S`, `MAX_EXERCISES`, `MAX_SETS_PER_EXERCISE`, `MAX_FUTURE`, `MAX_FLAT_SETS` | `app/schemas/workouts.py` | parsing ceilings = DB CHECKs; the product limits are `limits.workout` |
| `DAY_MAX`, `GOAL_MAX`, `MAX_SENT_VALUE`, `MAX_DAYS`, `MAX_SESSIONS`, `MAX_GRANTED_TYPES`, `MAX_FUTURE_DAYS`, `UNITS` | `app/schemas/activity.py` | plausibility and parsing bounds (above any real day, below a bug); DB CHECKs |
| `MAX_PURCHASE_TOKEN`, `MAX_SIGNED_TRANSACTION`, `MAX_RESTORE` | `app/schemas/subscriptions.py` | parsing bounds: a Play token is a few hundred characters, a StoreKit 2 JWS a few KB; 20 proofs a restore |
| `TIMEOUT_S` | `app/clients/play_billing.py` | infrastructure: Google API and key fetch timeout (10 s) |
| `RECONCILE_TIMEOUT_S` | `app/worker/main.py` | infrastructure: the hourly reconcile's arq timeout (600 s; 50 rows at ≤10 s each) |
| `PURGE_TIMEOUT_S` | `app/worker/main.py` | infrastructure: the nightly `purge_expired` arq timeout (30 min); its batches commit one by one, so a cut run loses nothing |
| `EXPORT_JOB_TIMEOUT_S` | `app/worker/main.py` | infrastructure: the export job's arq timeout (15 min); the build stops itself `CHECK_MARGIN_S` (20 s) earlier and marks the export `failed` |
| `DELETE_BATCH` | `app/clients/storage.py` | protocol: S3 takes at most 1000 keys per DeleteObjects call |
| `EXPORT_MAX_TRIES`, `RETRY_STEP_S`, `EMAIL_EXPIRES` | `app/worker/jobs/export.py` | infrastructure: an export job is tried 3 times (30 s, 60 s apart), then `failed`; its "ready" email is dropped after 24 h (no export file lives longer) |
| `MAX_PHOTO_BYTES`, `MB` | `app/schemas/uploads.py` | hard ceiling (D-14); `uploads.photo_max_mb` lowers it |
| `ADMIN_IMAGE_MAX_MB`, `ADMIN_IMAGE_MIN_PX`, `VIDEO_MAX_MB`, `VIDEO_MAX_S` | `app/schemas/uploads.py` | the D-14 admin upload bounds (user decision 2026-12-11); the `uploads` setting moves only inside them |
| `PASSWORD_MIN`, `PASSWORD_MAX` | `app/schemas/auth.py` | security; the minimum matches the app |
| `ADULT_AGE` | `app/schemas/me.py` | legal (18+) |
| `MAX_DEVICE_NAME`, `MAX_HEART_RATE_REF` | `app/schemas/imports.py` | protocol bounds (D-16: Bluetooth's 248) |
| `KEY_MAX_LENGTH`; `Field`/`StringConstraints` limits in `app/schemas/*` (names, heights, weights, tape, text lengths) | `app/schemas/` | parsing bounds and DB CHECKs |
| `DEFAULT_LIMIT`, `CATALOGUE_MAX_LIMIT`, `PERSONAL_MAX_LIMIT`, `FULL_WORKOUTS_MAX_LIMIT`, `CURSOR_MAX_LENGTH` | `app/core/pagination.py` | page sizes (protocol and load) |
| `ADMIN_PAGE_SIZE` (25), `ADMIN_CURSOR_MAX_LENGTH` (1,000), `ADMIN_MAX_PAGE` (10,000) | `app/core/pagination.py` | the admin table's page (user 2026-12-25), its cursor bound (protocol) and the furthest page number (offset bound) |
| `BULK_MAX_IDS` (100) | `app/schemas/admin_content.py` | one bulk request's work (2026-12-25) |
| `REPORT_STATUS_RANK`, `LEVEL_RANK`, `NEVER` | `app/repositories/admin.py`, `admin_content.py`, `admin_lists.py` | sort orders the admin shows, not settings |
| `EARLIEST`, `LATEST`, `MAX_OFFSET` | `app/core/instants.py` | timezone and date bounds |
| `OUTAGE_RETRY_AFTER_S` | `app/core/errors.py` | protocol (`Retry-After`) |
| `MIN_SECRET_BYTES` | `app/core/config.py` | security |
| `MAX_APP_VERSION_CHARS` | `app/middleware/access_log.py` | log bound |
| `CHECK_TIMEOUT_S` | `app/main.py` | readiness probe |
| `TIMEOUT_S`, `MAX_RETRIES` | `app/clients/ai.py` | infrastructure: the AI provider's timeout (60 s) and one retry before the first token |
| `MAX_MESSAGE_CHARS` | `app/schemas/coach.py` | parsing bound (API.md §13: ≤ 1000 characters) |
| `SETS_PER_STATEMENT` | `app/repositories/workouts.py` | Postgres bind-parameter limit |
| `SEARCH_MIN_SIMILARITY`, `SIMILAR_EXERCISES` | `app/repositories/catalogue.py` | code (ask): search tuning and how many similar exercises are shown |
| `EMAIL_MAX_TRIES`, `RETRY_DELAY_S` | `app/worker/main.py` | infrastructure (retries) |
| `UPLOAD_MAX_TRIES`, `RETRY_STEP_S` | `app/worker/jobs/uploads.py` | infrastructure (upload check retries, then `upload_failed`) |
| `UPLOAD_JOB_TIMEOUT_S`, `CHECK_MARGIN_S` | `app/worker/main.py` | infrastructure: the default worker's arq job timeout (300 s, arq's default spelled out); an upload check stops itself 20 s before its worker's job timeout and rejects the upload (`upload_failed`) |
| `VIDEO_JOB_TIMEOUT_S` | `app/worker/main.py` | infrastructure: the video worker's arq job timeout (probe 30 s + encode 300 s + 60 s for storage = 390 s); the video worker runs one job at a time (`max_jobs = 1`) |
| `STOP_GRACE_S`, `RESTART_DELAY_S` | `app/worker/inline.py` | infrastructure (`JOBS_MODE=inline`): running jobs get 20 s to finish when the API stops (arq queues the rest again); a worker loop ended by a Redis error starts again after 5 s |
| `JOBS_MODE`, `CRON_SECRET` | env (`app/core/config.py`) | deployment: where jobs run (ARCHITECTURE §10.2) and the outside scheduler's key; not product settings |
| JWT lifetimes (`ACCESS_TOKEN_TTL_S` 60–900, `REFRESH_TOKEN_TTL_DAYS` 1–90, `ADMIN_REFRESH_TOKEN_TTL_HOURS` 1–168) | env (`app/core/config.py`) | security, per deploy; staff sign-ins end 7 days after login (user 2026-12-27; was 12 h from admin security review S1, 2026-12-23). A staff session holds the admin's powers, so it is capped at one week; sign-out and suspension still block it at once. Bounds checked at settings load, so a typo can't start the server (sign-in review R5) |
| `ALLOWED_HOSTS` (JSON list; dev/test default `localhost`, `127.0.0.1`, `testserver`) | env (`app/core/config.py`) | security, per deploy: the API domain (infra/ sets it); staging and prod refuse `*` and local names |
| `DATABASE_SSL_ROOT_CERT` (CA file path; unset by default; a relative path is the backend folder's) | env (`app/core/config.py`) | security, per deploy (security review M1, 2026-12-27): every database connection becomes verify-full (`app/db/session.py` `tls_connect_args`, used by the API, workers, scripts and `alembic/env.py`). Redis has no TLS setting: plain `redis://` is an accepted risk (user decision 2026-12-27) |
| `ENCRYPTED_DB_MODES` (`require`, `verify-ca`, `verify-full`) | `app/core/config.py` | security: staging and prod refuse to start unless `DATABASE_URL` has one of these `ssl=` modes or `DATABASE_SSL_ROOT_CERT` is set, and when `REDIS_URL` and `CACHE_REDIS_URL` are the same server (host and port; review M4: the cache's LRU eviction is instance-wide) |
| `DB_POOL_SIZE` (4), `DB_MAX_OVERFLOW` (2) | env (`app/core/config.py`) | infrastructure, per deploy (2026-12-27): at most 6 connections per engine. Supabase's session pooler gives one database user its pool size (15 on the smallest compute) and refuses clients beyond it; with `JOBS_MODE=inline` the API and the jobs worker each hold an engine (12 at most; the video worker adds 6 only with an encoder). Raise them with the compute's pool size |
| `API_STATEMENT_TIMEOUT_S` (5), `JOB_STATEMENT_TIMEOUT_S` (60), `CONNECT_TIMEOUT_S` (5), `COMMAND_TIMEOUT_MARGIN_S` (5) | `app/db/session.py` | infrastructure: the database ends an API query after 5 s and a job's, the seed's or the restore script's after 60 s (`SET statement_timeout` on each new connection, not a startup parameter, which poolers may refuse); connecting gives up after 5 s; asyncpg's own `command_timeout` (statement timeout + 5 s) is the backstop if the server or pooler stops answering. `alembic/env.py` has none of these: migrations may run long |
| `REDIS_TIMEOUT_S` (2), `REDIS_OPTIONS` (health check 30 s) | `app/core/config.py` | infrastructure: every redis-py client (`REDIS_OPTIONS`) connects and reads within 2 s and pings a connection idle for 30 s before using it; arq's standalone workers get the connect timeout (arq 0.28 has no read timeout setting). Job timeouts are unchanged. A cache outage is not an error: the catalogue answers from the database and logs `catalogue_cache_unavailable` (error type only); auth and rate-limit Redis checks still fail closed |
| `HEALTH_PATHS` | `app/middleware/trusted_host.py` | protocol: `/healthz`, `/readyz` skip the Host check (the ALB's health check sends the task's IP) |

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
- `HISTORY_MESSAGES` (6): how much of a conversation the coach remembers is a product choice, but it is also the
  main lever on input tokens (cost). Kept in code.
- The proposed `coach` ranges (above), and the two token prices: placeholders until you set them.
- `MAX_ROUTINES` (200): a proposal. There was no cap to reuse (Premium has none).
- The proposed ranges for `limits.daily.new_meals` (40–400), `plans.free_routines` (1–20) and the
  `uploads.photo_max_mb` floor (1).
