# workoutIQ backend: API

Status: **§3 (except Apple, phase 1b), §5 `/v1/me`, `/profile`, `/settings`, `/consents` and §17
`/v1/meta/app-config` are built (phase 1); §6, §7 `GET /v1/programs*`, §10 `GET /v1/nutrition/foods*` and
`/meal-plans`, and `/v1/meta/catalog` are built (phase 2); §4 C1–C4 and the first two §4.5 reads are built
(phase 3); §4 C5–C9, the third §4.5 read and §8 are built (phase 4a); §9 is built (phase 4b, security fix round 1 done);
§5 goals, active program and avatar, §7 routines and favourites, §10 the food log and water, §11 and §12 are built
(phase 5, fix round 1 done); §13 (phase 6), §14 (phase 7) and §15 (phase 8) are built; `GET /v1/catalog` is built and
the 3D model routes are removed (2026-12-12, DECISIONS D-22); the reads a phone needs to restore an account
after log-in (`include=sets`, the whole food and water logs, C10, C11, `updated_at`, group icons) are built
(2026-12-15); the rest is plan.** Date: 2026-12-15. Tables are in [DATA_MODEL.md](DATA_MODEL.md); design reasons in
[ARCHITECTURE.md](ARCHITECTURE.md).

---

## 1. Conventions

**Prefix.** Every path starts with `/api` (spec §23 "API prefix: `/api/v1`"). The tables below write paths from
`/v1`, the same way the Flutter contract does (PLAN.md backend contract; `sync_api.dart`). The phone's base URL is
`https://<host>/api`. Health checks `/healthz`, `/readyz` and `/metrics` sit outside `/api`.

**Auth column.**

| Mark | Meaning |
|---|---|
| P | public, no sign-in |
| U | signed-in person (phone: `Authorization: Bearer <access>`; admin: cookie). Private data is the caller's own only; another person's id → 404 |
| U★ | signed in **and** Premium (spec §26), else 403 `premium_required`. Except for the AI coach, only while `plans.limits_enabled` is on (off by default, DECISIONS D-24); off: open to everyone |
| S `area.action` | staff, checked against `admin_demo.json roles.matrix` (`admin`, `content_editor`, `support`), else 403 `forbidden`. Only in a sign-in made on the admin site: a staff account signed in on the phone gets 403 `forbidden` on every admin route and is an ordinary user there (user decision 2026-12-10; ARCHITECTURE §6.4). Cookie + `X-CSRF-Token` on writes |
| W | store webhook, verified by signature, no user |

**Headers.**

| Header | Direction | Use |
|---|---|---|
| `Idempotency-Key` | request | Required on POSTs marked **IK**. Accepted on every PUT/DELETE (the phone sends it on every write). See ARCHITECTURE §8 |
| `X-App-Version` | request | phone/admin version, for logs and `min_app_version` |
| `X-Request-ID` | both | echoed; also in every error body |
| `ETag` / `If-None-Match` | both | catalogue reads → 304 |
| `Retry-After` | response | with 429 and 503 |

**Pagination** (marked **Pg**, built with fastapi-pagination): `?limit=` (default 50; max 200 on personal lists,
500 on catalogue and admin lists) and `?cursor=` (opaque, ≤200 characters; a cursor the server didn't issue → 422
`field_invalid` on `cursor`). Response: `{ "items": [...], "next_cursor": "..." | null }`; admin and catalogue lists
also return `"total"`. Admin lists differ (§19 "Lists"): `limit` default 25, server-side filters and `sort`/`order`,
cursors up to 1,000 characters and tied to their list. Personal lists (workout history) page by keyset on their sort columns, so a row added while
paging never shifts a page; they have no `total`.

**Shorthand in the tables.** `Workout`, `Exercise`, … are the response objects in §20. `→ 200 X` means the response
status and body. `→ 204` means no body. Errors list only the endpoint's own cases; 401, 429 and 5xx can happen
everywhere.

---

## 2. Errors

One format for every error (ARCHITECTURE §12):

```json
{ "error": { "code": "validation_failed", "message_key": "errors.validation_failed", "params": {},
             "fields": { "exercises[0].sets[2].reps": { "key": "errors.reps_range", "params": { "min": 0, "max": 3600 } } },
             "details": {}, "request_id": "…" } }
```

One row per code; the list, statuses and English wording live in `app/core/messages.py` (`ErrorCode`,
generated to [messages.md](messages.md) by `make messages`), and `tests/unit/test_messages.py` fails if this
table and the enum differ.

| HTTP | `code` | When | Phone sync maps to |
|---|---|---|---|
| 400 | `bad_request` | body is not JSON | invalid |
| 401 | `unauthenticated` | no or bad token | signedOut |
| 401 | `token_expired` | access or refresh token expired | signedOut |
| 401 | `token_reused` | a used refresh token came back; its sign-in is revoked | signedOut |
| 401 | `session_replaced` | the account signed in on another device (one device at a time), so this one's access and refresh tokens stopped | **signedOut (new, §4.6); can show "signed in on another device"** |
| 401 | `invalid_credentials` | wrong email or password (also unknown email and unfinished sign-up) | — (sign-in screen) |
| 403 | `forbidden` | role can't do it | — (admin only) |
| 403 | `account_suspended` | suspended account | **signedOut (new, §4.6)** |
| 403 | `csrf_failed` | admin write without the CSRF header | — |
| 403 | `premium_required` | a Premium-only part on the free plan: always the AI coach's model answers; and while `plans.limits_enabled` is on (off by default, D-24) a premium program's body, a 4th custom routine, `/v1/progress` beyond `plans.free_progress_ranges` or with `strength=true` | **don't retry; keep the item local**. It is tried again when the app next opens; no upgrade prompt until real payments exist (D-24) |
| 404 | `not_found` | missing, or another person's record | — (sync endpoints don't return 404, §4.4) |
| 405 | `method_not_allowed` | the path exists, not with this method | invalid |
| 409 | `conflict` | a business rule blocks it; `details` says why (`reason`) and what blocks (e.g. `{"reason": "published_programs", "programs": [{"id": "full_body_3day", "name": "Full body, 3 days"}]}`) | — (admin only) |
| 409 | `purchase_linked_elsewhere` | `POST /v1/subscriptions/verify` or `/restore`: the store purchase is already linked to another account (one purchase, one account), or the purchase names another account (Apple `appAccountToken` / Google `obfuscatedExternalAccountId`) | — (the subscription screen shows the copy) |
| 413 | `payload_too_large` | body over the limit (1 MB; sync batch 5 MB) | **invalid (new, §4.6)** |
| 415 | `unsupported_media_type` | a body sent with a `Content-Type` other than `application/json` | invalid |
| 422 | `validation_failed` | field errors in `fields` | invalid |
| 422 | `code_invalid` | any failed email code: wrong, expired, used, replaced, out of tries, unknown email | — (code screen) |
| 422 | `not_staff` | admin sign-in by a non-staff account | — (admin only) |
| 422 | `google_sign_in_failed` | Google sign-in: the code is used, expired or another app's | copy_states.errors |
| 422 | `google_email_unsupported` | Google sign-in with an address Google doesn't run | copy_states.errors |
| 422 | `google_other_account` | account deletion confirmed with another Google account | copy_states.errors |
| 422 | `sign_up_needed` | Google sign-in by someone new: send `sign_up` too | the sign-up question |
| 422 | `client_uuid_mismatch` | C1: the body's `client_uuid` isn't the one in the path | invalid |
| 422 | `workout_not_synced` | C2 before the workout's C1 (the phone always sends C1 first) | invalid |
| 422 | `idempotency_key_reused` | an IK POST (food log, measurements) whose `Idempotency-Key` came within 24 h with a different body (ARCHITECTURE §8) | invalid (a bug: the phone makes a new key per new write) |
| 422 | `hr_sync_off` | C6 while the person's "Save heart rate to your account" switch is off on the server (C8, D-16) | invalid (the phone turns the switch on with C8 before it sends heart rate) |
| 422 | `activity_sync_off` | an activity write (`POST /v1/activity/sync`, `PUT /v1/health-connections/{platform}`) while the person's "Save activity to your account" switch is off (§9, D-8) | — (the Activity tab turns the switch on with `PUT /v1/me/settings` first) |
| 422 | `not_granted` | **never a response status**: only as a row's `code` in a 200 `POST /v1/activity/sync` answer (`rejected`), for a metric or session the person didn't allow (`granted_types`) | — (the row is dropped; the phone should stop sending that type) |
| 422 | `out_of_range` | **never a response status**: only as a row's `code` in a 200 `POST /v1/activity/sync` answer (`rejected`), for a day total or session whose values are outside what a day or session can hold (§9 ranges) | — (the row is dropped; the others are stored) |
| 422 | `file_type_not_allowed` | **never a response status**: an `Upload`'s `reason` when rejected: the type sniffed from the bytes isn't JPEG, PNG or WebP (the declared `content_type` and any name are ignored), or the image is animated | — (show the copy; pick another photo) |
| 422 | `file_too_large` | an image sent to the API, or a staged upload's `reason`: over the size limit in force (over the 5 MB ceiling: 413 `payload_too_large`), or over 40 megapixels (12 for PNG, WebP and progressive JPEG) | refuse the photo |
| 422 | `file_unreadable` | **never a response status**: an `Upload`'s `reason`: nothing was uploaded, or the image is truncated or corrupt | — |
| 422 | `purchase_invalid` | `POST /v1/subscriptions/verify`: the store's server doesn't confirm the purchase (unknown, not paid yet, another app's, or not one of our products) | — (the subscription screen shows the copy; nothing changes) |
| 422 | `photo_limit_reached` | `POST /v1/progress-photos/uploads` when the person already keeps `uploads.max_photos_total` progress photos (user decision 2026-12-10; avatars don't count) | — (show the copy: delete some photos to add more) |
| 422 | `file_has_hidden_content` | **never a response status**: an `Upload`'s `reason`: data after the image's end (a second file appended) or script / executable markers in its metadata (ARCHITECTURE §11a); the file is deleted | — (re-save the photo on the phone and try again) |
| 422 | `image_too_small` | **never a response status**: an admin exercise image's `reason`: its shorter side is under `uploads.image_min_px` (D-14) | — (admin: pick a larger image) |
| 422 | `video_too_long` | **never a response status**: an admin exercise video's `reason`: longer than `uploads.video_max_s` (D-14) | — (admin: trim it) |
| 429 | `rate_limited` | too many requests; `params.retry_after_s` and `Retry-After` | server (retry) |
| 429 | `coach_daily_limit` | `POST /v1/ai-coach/chat` after the day's `coach.daily_messages` model answers (UTC day); `params {daily_limit, retry_after_s}` and `Retry-After` (seconds to the next UTC day). Red-flag and safety messages are still answered | — (the coach screen shows the copy; `/v1/ai-coach/usage` has the numbers) |
| 500 | `server_error` | bug | server (retry) |
| 503 | `unavailable` | the database or Redis can't be reached (or refused for a passing reason, e.g. a deadlock); `Retry-After: 5` | server (retry) |
| 503 | `coach_disabled` | the coach is switched off (`coach_enabled` false) or the server has no AI key | — (the coach screen shows "unavailable") |
| 503 | `coach_quota_reached` | the coach's monthly budget (`coach.monthly_budget_inr`, everyone together, UTC month) is used up; until the next month | — (the same) |
| 503 | `store_unavailable` | a purchase or store notification can't be checked: the store's server failed or can't be reached, or that store isn't set up on this server (`Retry-After` when the store failed) | — (try again later; a store resends its notifications) |
| 503 | `video_uploads_off` | admin only: a video upload started on a server that checks no videos (jobs run inside the API, `JOBS_MODE=inline`, and no `VIDEO_ENCODER_URL`; ARCHITECTURE §10.2) | — (admin) |
| 503 | `upload_failed` | **never a response status**: an `Upload`'s `reason` when the worker couldn't check the file after 3 tries (storage or database down) | — (upload the photo again) |

`message_key` is always `errors.<code>`. One `code_invalid` for every code failure, so the answer tells a
guesser nothing.

Field keys (`fields[path].key` = `errors.<key>`, `FieldError` in `app/core/messages.py`):

| Key | Params |
|---|---|
| `errors.field_required` | |
| `errors.field_invalid` | |
| `errors.too_short` | `{min}` |
| `errors.too_long` | `{max}` |
| `errors.too_small` | `{min}` |
| `errors.too_large` | `{max}` |
| `errors.email_invalid` | |
| `errors.password_too_short` | `{min}` |
| `errors.password_too_long` | `{max}` |
| `errors.password_common` | |
| `errors.password_wrong` | |
| `errors.age_under_18` | `{min}` |
| `errors.already_used` | |

Field paths use the admin's form: `exercises[0].sets[2].reps`; an error about the whole body has the path
`body`. Limit params are always `{min}` / `{max}`.

`message_key` / `fields[].key` values are copy keys. The full list goes to content-curator in phase 1 to add to
`copy_states.json` (phone) and `copy_admin.json` (admin).

---

## 3. Auth (`app/api/v1/auth.py`)

| Method | Path | Auth | Request → Response | Notes |
|---|---|---|---|---|
| POST | `/v1/auth/register` | P | `{email, password, full_name?, date_of_birth?, adult_confirmed: true, accepted: {terms: "v1", privacy_notice: "v1"}}` → **202** `{verification: "sent"}` | spec §23 example. 422 `validation_failed` with field keys `errors.password_too_short`, `errors.password_common`, `errors.age_under_18` (on `date_of_birth` or `adult_confirmed`). Same 202 for an email that already has an account (see note). 429 inside the 60 s code cool-down |
| POST | `/v1/auth/verify-email` | P | `{email, code, password, full_name?, date_of_birth?, adult_confirmed: true, accepted: {terms, privacy_notice}}` → 200 `{user: Me, tokens: Tokens}` | the first sign-in after register: the register body plus `code`, same rules and field keys. **Stores the sign-up**: profile, consents (timestamped now), password, verified (ARCHITECTURE §6.1, D-21). Register only checks the body; the app sends what the register screen collected, or asks again if the code is opened later. A finished sign-up → 422 `code_invalid`. Any failure → 422 `code_invalid` (§2). 20/h per IP, 10/h + 30/day per email |
| POST | `/v1/auth/verify-email/resend` | P | `{email}` → 202 `{verification: "sent"}` | always 202; a fresh code only for an unverified account. 60 s cool-down (was 30 s; demo.json `resend_cooldown_s` should follow), 5 / hour per email |
| POST | `/v1/auth/login` | P | `{email, password}` → 200 `{user: Me, tokens: Tokens}` | spec §23 example. Signs out the account's other device (one device at a time, any client); when that sign-in was live, the owner gets a "new sign-in" email (client and time, no IP; "Not you? Reset your password"). 401 `invalid_credentials` (same for an unknown email and for an unfinished sign-up, which has no password yet; nothing is sent — the app can offer "finish sign-up", which registers again or resends the code), 403 `account_suspended` |
| POST | `/v1/auth/refresh` | P (refresh token) | `{refresh_token}` → 200 `Tokens`. Admin: no body, `wiq_rt` cookie + `X-CSRF-Token` → **204** with new cookies | spec §23 example. Rotation. Two refreshes sent at once with the same token both get 200 (15 s grace after the rotation; both get the same next refresh token), so the phone needn't serialise refreshes. A replaced token after the 15 s → 401 `token_reused` and the sign-in ends. Signed in on another device since → 401 `session_replaced` (not theft). Signed out (even within 15 s) → 401 `unauthenticated`; expired JWT → 401 `token_expired`. The sign-in lasts 30 days from a phone login and 7 days from an admin login (12 hours from 2026-12-23, admin security review S1; 7 days by the user 2026-12-27); refreshing doesn't extend it. There is no idle limit: an unused admin sign-in still refreshes until its 7-day end (user 2026-12-25). An access token never outlives its sign-in: the last one before the end gets a shorter `access_expires_in` (staff session review S3); cookies last as long as the sign-in |
| POST | `/v1/auth/logout` | U | → 204 | ends the sign-in of the access token (`fam` claim; a device that was already replaced leaves the new one alone) and blocks its access tokens at once; an expired access token is accepted here. A `refresh_token` in the body is ignored. Admin: clears cookies |
| POST | `/v1/auth/password/forgot` | P | `{email}` → 202 | always 202 (no account-exists hint); a code is sent only to a verified account (an unfinished sign-up has no password) |
| POST | `/v1/auth/password/reset` | P | `{email, code, new_password}` → 204 | ends the session at once. Code (D-6 default, phase 1); same 422 `code_invalid` and limits as verify-email |
| POST | `/v1/auth/password/change` | U | `{current_password, new_password}` → 200 `Tokens`. Cookies + `X-CSRF-Token`: → **204** with new cookies | this device stays signed in with a **new pair** (store it) of the same client: an admin sign-in stays admin and keeps its 7-day end, a phone one stays phone (sign-in review R2); the old pair stops at once, so a stolen copy of it is useless. Wrong current password → 422, field `current_password` key `errors.password_wrong` (counts toward the sign-in pause). The caller's sign-in has ended (signed out, replaced, or past its end), also when that happens while the change runs → 401 `unauthenticated` and the password is not changed (staff session review S1, 2026-12-23). While sign-in is paused for the email → 429 `rate_limited` with `Retry-After` and `params.retry_after_s` (the pause's time left; the password isn't checked, so the right one doesn't extend the pause; user decision 2026-12-12). 5 / min per user |
| POST | `/v1/auth/email/change` | U | `{new_email, password}` → 202 `{verification: "sent"}` | emails a code to the new address (template `change_email`); nothing changes yet. Wrong password → 422, field `password` key `errors.password_wrong` (counts toward the sign-in pause, as for password change). The address the account has now → 422, field `new_email` key `errors.already_used`. An address another account has → the same 202, and its owner gets `account_exists` (no hint). 5 / min per user, plus the code send limits |
| POST | `/v1/auth/email/change/confirm` | U | `{new_email, code}` → 204 | the account signs in with the new email from now on; this device stays signed in. The code works only for the address it was sent to; same 422 `code_invalid` as verify-email. The old address is told (`email_changed`), and a reset code sent to it and its linked Google account stop working. An unfinished sign-up with the new address is removed |
| GET | `/v1/auth/google/start?challenge=` | P | 302 | opened in the phone's browser; `challenge` = PKCE S256 of a secret the app made. To Google's account page, or back to the app with `error` (`unavailable`: not set up; `rate_limited`: 20 / hour per IP) |
| GET | `/v1/auth/google/callback?state=&code=` | P | 302 | Google sends the browser here (`GOOGLE_REDIRECT_URL`). Always on to `com.workoutiq.app://google` with `code` (one use, 10 minutes) or `error`: `cancelled`, `google_sign_in_failed`, `unavailable` |
| POST | `/v1/auth/google` | P | `{code, verifier, sign_up?: {adult_confirmed, accepted, full_name?, date_of_birth?}}` → 200 `{user: Me, tokens: Tokens}` | D-7. `code` from the app link, `verifier` the secret behind `challenge`. A known Google account, or one whose email has an account (it is linked), signs in like login. Someone new → 422 `sign_up_needed` and nothing is stored; the same call with `sign_up` makes the account, without a password (`Me.has_password` false; password reset sets one). Used, expired or wrong code or verifier → 422 `google_sign_in_failed`. An address Google doesn't run (not Gmail or Workspace) → 422 `google_email_unsupported`, the same with and without an account. 20 / hour per IP |
| POST | `/v1/auth/apple` | P | `{id_token, nonce, full_name?}` → 200 `{user, tokens, created}` | D-7 |
| POST | `/v1/auth/admin/login` | P | `{email, password}` → 200 `Session` `{user_id, email, name, role, expires_at}` + cookies `__Host-wiq_at`, `wiq_rt`, `__Host-wiq_csrf` | staff only; non-staff → 422 `not_staff` (admin `sign_in` copy). Wrong password → 401 `invalid_credentials`. The sign-in lasts 7 days ("Remember me" was removed by the user 2026-12-26). `expires_at` (ISO 8601 UTC) is the sign-in's end; refreshes and password changes keep it, and the `wiq_rt` cookie's `Max-Age` counts down to it |

`Tokens` = `{access_token, access_expires_in: 900, refresh_token, token_type: "Bearer"}` (`access_expires_in` is less in the sign-in's last 15 minutes).
Note on existing emails: register answers 202 for an email that already has an account too, and emails the owner
instead ("someone tried to use your address; sign in or reset your password"), so the endpoint can't be
used to test which emails have accounts (OWASP). **Decided.** The app's register → code step (PLAN.md v0.4) stays
the same; tokens come from the verify step.

---

## 4. Workouts sync — the Flutter contract (`workouts.py`, `heart_rate.py`, `privacy.py`)

### 4.1 Contract rows (PLAN.md backend contract; `sync_api.dart`)

| # | Flutter call | Method + path | Auth | Request → Response | Idempotency |
|---|---|---|---|---|---|
| C1 | `uploadWorkout` | PUT `/v1/workouts/{client_uuid}` | U | `WorkoutUpload` (§4.2) → **201** `Workout` when new, **200** `Workout` when it existed (same or replaced). Body has `id` (server UUID) → the phone keeps it as `serverId` | `Idempotency-Key: <client_uuid>`; path client_uuid must equal body `client_uuid` (else 422 `client_uuid_mismatch`) |
| C2 | `uploadSets` | PUT `/v1/workouts/{client_uuid}/sets` | U | `[SetUpload + exercise_id]` (flat list, every set of the workout) → 200 `{workout_id, sets: [{client_uuid, id}]}` | Sets reconciled by set `client_uuid`: update, insert, delete missing. Workout missing → 422 `workout_not_synced` (the phone always sends C1 first). **The phone no longer sends C2** (2026-12-15): C1 stores every set, so C2 only repeated it and used the day's limit twice. The endpoint stays |
| C3 | `delete(kind: workout)` | DELETE `/v1/workouts/{client_uuid}` | U | → **204**, also when already gone | `Idempotency-Key: <client_uuid>`, the workout's own; accepted, not needed |
| C4 | `delete(kind: auto_reps)` | DELETE `/v1/me/auto-reps` | U | → 204 | Sets `auto_reps = NULL` on all the person's sets; keeps kg, reps, method, confidence, corrected (sync_privacy.json `deletion_scopes`). **The phone no longer sends C4** (2026-12-15): automatic counting is gone, and "Delete counting data" with it. The endpoint stays |
| C5 | `delete(kind: imported_workouts)` | DELETE `/v1/me/imported-workouts` | U | → 204 (also when there are none) | Deletes imports, notes, merge choices, and the heart rate that came from them: every `imported` summary, and the `workout` summaries of the workouts an import was merged into (`duplicate_choice = merge` + `overlaps_workout_client_uuid`, the caller's own only). A merged workout's own summary goes too; the phone sends it again after the edit (sync_privacy.json `deletion_scopes.imported_workouts.also`). **The phone no longer sends C5** (2026-12-15): each import is deleted by its own C10. The endpoint stays |
| C6 | `uploadHeartRate` | PUT `/v1/heart-rate/{kind}/{id}` | U | `HeartRateUpload` (§4.2) → 200 `HeartRateSummary` (also for a repeat or an edit) | `kind` ∈ `workout` (id = workout client_uuid, any case) · `imported` (id = `{platform}:{record id}`, e.g. `health_connect:3f1c…`, the C9 path's two parts; §4.3). One summary per (person, kind, id): a repeat replaces it, and the same record id on two platforms is two summaries. 422 `hr_sync_off` while the person's switch is off on the server (D-16, see C8) |
| C7 | `delete(kind: heart_rate)` | DELETE `/v1/me/heart-rate` | U | → 204 (also when there are none) | All summaries, own and imported. Leaves the switch as it is. **The phone no longer sends C7** (2026-12-15): turning the switch off (C8) deletes the summaries on the server. The endpoint stays |
| C8 | (switch, new) | PUT `/v1/me/settings` with `{hr_to_account: true|false}` | U | → 200 `Settings` | Default off (D-16). Turning it on records the person's consent (`user_consents` kind `heart_rate`, the switch's notice version, the time); turning it off marks that consent withdrawn and also runs C7 on the server, all in the same transaction; an upload already in flight finishes first and is deleted with the rest, a later one gets `hr_sync_off`. **The phone must send C8 (on) before its first C6** |
| C9 | (to be designed in the contract) imported-workout upload | PUT `/v1/imported-workouts/{platform}/{source_record_id}` | U | `ImportedUpload` (§4.2) → **201** `ImportedWorkout` when new, **200** when it existed (same or replaced) | Identity is the path (`platform` ∈ `health_connect`, `healthkit`); one row per (person, platform, record id). `Idempotency-Key` optional. Heart rate never travels here (C6, under the switch). **The phone sends C9 again whenever the import's computed overlap or its choice changes**, including when a workout is logged, edited (start or duration) or deleted, so `overlaps_workout_client_uuid` and `duplicate_choice` (and with them History) stay right. **New endpoint; fills the contract's open item** |
| C10 | (new, 2026-12-15) one import removed | DELETE `/v1/imported-workouts/{platform}/{source_record_id}` | U | → **204**, also when already gone | C5 for one import: its note and merge choice, its own heart rate (`imported`, `{platform}:{source_record_id}`), and, if it was merged (`duplicate_choice = merge`), the `workout` heart rate of the workout it was merged into, which the phone sends again if that workout still has one. While another import is still merged into that workout, its heart rate stays. An import kept apart (`keep_both`) leaves the workout's heart rate alone. `Idempotency-Key` accepted, not needed. Sync limit 120 / min; it doesn't count toward the daily health cap. Sending the record again (C9) creates it again |
| C11 | (new, 2026-12-15) one heart-rate summary removed | DELETE `/v1/heart-rate/{kind}/{id}` | U | → **204**, also when already gone | The same `kind` and `id` as C6 (a bad one → 422 on `kind` / `id`). Deletes only that summary; the workout or import stays. For separating an import that was merged into a logged workout: delete the workout's summary, then send the import's own with C6. Works while the switch is off too. `Idempotency-Key` accepted, not needed. Sync limit 120 / min, like every health write; like the other deletes it doesn't count toward the daily health cap, so a removal is never refused for a day |

Responses map to the phone's `SyncOutcome` exactly as the contract says: 2xx ok · no connection offline · 5xx/429
retry · 401 signed out · 422 invalid. Additions in §4.6.

### 4.2 Request bodies (from `sync_service.dart payload()` and the Freezed models, snake_case)

```text
WorkoutUpload {
  id:          string ≤64            // phone's local id, optional
  client_uuid: uuid                  // required, = path
  routine_id:  string ≤64 | null     // program routine key or custom routine id; not checked against the catalogue
  name:        string 1–80
  started_at:  ISO 8601 with offset  // required; not more than 24 h in the future
  duration_s:  int 1–86400           // "end after start"
  notes:       string ≤2000 | null
  exercises:   [ { exercise_id: catalogue key (must exist: published, archived, or one this person logged
                                 before in any status, so old workouts sync after an unpublish; D-14),
                                 or `custom:<client_uuid>` of the person's own exercise (§7a; also a deleted one),
                   sets: [SetUpload] ≤100,
                   superset: int 1–50 | null } ] ≤60   // optional; same number = one superset (§4.6 item 14)
}
SetUpload {
  client_uuid: uuid | null           // required when done; the phone sends null for a skipped set
  kg:          number 0–1000         // per dumbbell; bodyweight 0; stored to 0.01
  reps:        int 0–3600 | null     // seconds for timed exercises; required when done, null when done = false
  done:        bool
  method:      manual | camera | imu | watch | fused   (unknown → 422; the phone maps unknown to manual before sending)
  confidence:  number 0–1 | null     // stored to 0.001
  corrected:   bool
  auto_reps:   int 0–3600 | null
}
ImportedUpload {
  type:             strength_training | walking | other
  started_at:       ISO 8601 with offset       // same range and 24 h future limit as WorkoutUpload
  duration_s:       int 1–86400          // the ranges here and in the table: outside → that row is `out_of_range`
  recorded_by:      string ≤120 | null
  note:             string ≤500 | null
  duplicate_choice: merge | keep_both | null    // the phone's `choice`; null = not chosen ("pending" in its export)
  overlaps_workout_client_uuid: uuid | null     // the logged workout it overlaps, if any (its client_uuid, not
                                                // the phone's local id); may name a workout not synced yet
}
HeartRateUpload {
  average_bpm:      int 25–250
  max_bpm:          int 25–250, ≥ average_bpm
  device:           string ≤248 | null          // the device's name as shown, never its address
}                                               // = the phone's HeartRateSummary.toJson()
```

Unknown fields are ignored (so a newer phone can add fields). Body limit 5 MB on `/v1/workouts*` (1 MB elsewhere).
C2's flat list holds at most 6,000 sets (60 × 100), and the workout it leaves must keep C1's bounds: a set that
would make a 61st exercise or a 101st set in one exercise → 422 `field_invalid` on that set (`[i].exercise_id` /
`[i]`). Two sets with the same `client_uuid` in one upload → 422
`field_invalid` on the second. Text fields refuse NUL characters. `started_at` (and history's `from`/`to` and cursor) must be in [2000-01-01, 2100-01-01) UTC with a
whole-minute offset of at most ±18 h. C2 places each set in the first block of its `exercise_id`; an exercise not
in the workout yet becomes a new block at the end.

### 4.3 Validation bounds (gym guide §10 "Validation rules"; PLAN.md "Backend (when backend/ exists)")

| Field | Rule | Why this number |
|---|---|---|
| `reps`, `auto_reps` | 0–3600 | the app puts seconds in `reps` for timed sets ("20–45 s"); an hour is a safe ceiling |
| `kg` | 0–1000, stored to 0.01 (more decimals are rounded) | above any real lift; the app has no upper bound today (Flutter change in BUILD_PLAN phase 3) |
| `confidence` | 0–1 | gym guide §10 |
| `duration_s` | 1–86 400 | end after start; one day max |
| `started_at` | ≤ now + 24 h | clock-skew allowance |
| exercises / sets | ≤ 60 / ≤ 100 per exercise | resource bound |
| `done=false` | `reps` must be null | the phone's skipped-set rule |
| `done=true` | `reps` and `client_uuid` required | every saved set the phone marks done has both |
| `average_bpm`, `max_bpm` | 25–250, max ≥ average | the phone keeps only readings in 25–250 (hr_parse.dart, hr_summary.dart) |
| health record id (C9 path; C6 `imported` id is `{platform}:` + it) | 1–255 printable ASCII characters, no space or `/` | Health Connect and HealthKit ids are UUID strings; one path segment. A C6 `imported` id without a known platform → 422 `validation_failed` on `id` |
| `device` | ≤248 characters | Bluetooth's own limit for a device name |
| C6 + C9 per day | 500 per person in any 24 h (`health_day`, decided 2026-12-10), plus the 120 / min sync limit | only uploads that pass validation and the switch check count (a 422 never uses the day up). A first import of 30 days is far below it; a larger first heart-rate backfill may run over more than one day (429 `rate_limited` with `Retry-After`, which the phone already retries) |

The phone checks kg/reps before Save, so the server "should never reject a saved workout" (sync_privacy.json
failure note). The server bounds are therefore wider than any value the app can produce; a contract test feeds
every saved-workout fixture from the Flutter tests through the validator.

### 4.4 Server behaviour per status

- **C1 twice with the same body** → 200 with the same `Workout` (no copy), read back from the database (the
  server keeps only a hash of the body, never the body). C2 the same: 200 with the same set ids. Any other write
  of the workout in between (C2, an edit, C3) makes the next repeat apply again.
- **Workout writes per day:** at most 100 C1 + C2 calls per person in any 24 h (user decision 2026-12-16; 50
  before); the 101st → 429 `rate_limited` with `Retry-After` (up to a day). The phone already treats 429 as retry: **no new
  mapping**, but a long backlog may wait until the next day.
- **C1 with the same client_uuid, new body** (an edit) → 200, replaced. Last write received wins (ARCHITECTURE §7).
- **C3 on a workout that isn't there** → 204 (never 404), so a retried deletion succeeds.
- **C6 for a workout not yet on the server** → 200; the summary is stored by reference (the workout's client_uuid)
  and is part of the workout from the moment it arrives (C1's answer, `GET /v1/workouts/{client_uuid}`). A
  summary or import never points at a server id, so the phone may send them in any order.
- **C6 and C9 twice** → one row; the second answers 200 with the stored values (a plain upsert by the path's
  identity: no replay cache, no lock, nothing in Redis).
- **C3** also deletes the workout's heart-rate summary, also one whose workout never reached the server.
- **C2 for a workout that isn't the caller's** (or isn't there) → 422 `workout_not_synced`, the same answer as
  for a missing one.
- **Two writes of the same workout at once** (C1, C2 or C3) → the second waits up to 5 s for the first, then
  429 with `Retry-After: 1`.
- **Database or Redis unreachable** → 503 `unavailable` with `Retry-After: 5` (the phone retries).
- Sync endpoints never return 404 or 409. One exception the router makes before any endpoint runs: a path id
  containing `%2F` or exactly `..` → 404 (it isn't one path segment). Real ids are UUIDs, so the phone never
  sends one.

### 4.5 History reads (phone uses these after a reinstall or on a second phone)

| Method | Path | Auth | Request → Response | Notes |
|---|---|---|---|---|
| GET | `/v1/workouts` | U | `?from=&to=&cursor=&limit=` → 200 Pg `[WorkoutSummary]` | spec §23 example "GET /workouts". Newest first (`started_at`, then `id`); `from` inclusive, `to` exclusive, both ISO 8601 with offset. No `total`. Includes imported workouts shown in History (`source: app|imported`) — the `workout_history` view: as the phone shows them, an import kept as a separate workout (`keep_both`) or not overlapping any workout (no choice, no overlap); a merged or undecided one stays out. An imported row has `client_uuid: null`, `name` = its type key (`strength_training`, …; the app uses its own words) and 0 exercises and sets |
| GET | `/v1/workouts?include=sets` | U | `?from=&to=&cursor=&limit=` → 200 Pg `[Workout]` | built 2026-12-15, for restoring an account. The same order and range as without it, each item exactly the `Workout` of `GET /v1/workouts/{client_uuid}`. `limit` at most **50** (default 50; more → 422 `too_large` on `limit`). **A page can hold fewer than `limit`**: it ends before 6,000 sets in all (50 ordinary workouts have about 1,200), so read on until `next_cursor` is null. Another `include` → 422. At most 60 reads a minute per person, shared with `GET /v1/workouts/{client_uuid}` (429 `rate_limited`). **Imported workouts are never in it**, whatever their duplicate choice: they have no exercises or sets, and `GET /v1/imported-workouts` has them whole, with note, choice and heart rate. So a page can differ from the one without `include`. Keep the same `include` while following a cursor |
| GET | `/v1/workouts/{client_uuid}` | U | → 200 `Workout` (with exercises, sets, heart rate if stored) | 404 if not the caller's. 60 / min per person, shared with `include=sets` |
| GET | `/v1/imported-workouts` | U | Pg → `[ImportedWorkout]` | incl. ones waiting for a duplicate choice. Newest first (`started_at`, then `id`), keyset, no `total` |

Spec §23 / gym guide examples **not built**, with reasons: `POST /v1/workouts` and
`POST /v1/workouts/{id}/complete` (server-started workouts; the app is local-first and uploads finished workouts
with PUT, decision 2026-12-09); `PATCH /v1/workouts/{id}`, `POST/PATCH/DELETE /v1/workouts/{id}/sets/{set_id}`
(gym guide §10; replaced by C1/C2 create-or-replace with client UUIDs, which the Flutter engine already uses).

### 4.6 Contract changes (the only ones)

1. **`403 account_suspended`** → `signedOut` (stop, no retry). The phone maps it (`ApiError.endsSignIn`).
2. **`413 payload_too_large`** → `invalid`. The phone maps it, like any other refusal.
3. **C9 is new** (the contract said "an imported-workout upload endpoint is still to be designed").
4. **C8 is new**: the server needs to know the switch state to refuse heart-rate uploads while it's off. The
   phone sends C8 in both directions and no longer calls C7.
5. **New code on 401 (user decision 2026-12-10, one device at a time):** `401 session_replaced` is still
   `signedOut` (401 already maps there), but the app should show "You were signed out because your account was
   signed in on another device." instead of a generic sign-in prompt, plus **"Not you? Reset password"** (to the
   forgot-password flow; the owner also gets an email about the new sign-in). It comes from `/v1/auth/refresh`
   and from any authenticated call once another device signs in.
6. `sync_privacy.json idempotency.server_id` says later edits "are PATCHed"; the engine actually PUTs to the same
   client_uuid. **The server follows the engine (PUT).** The JSON wording should be updated by content-curator.
7. **C6 `imported` id is `{platform}:{record id}`** (security review L1, 2026-12-10), the same two parts as the C9
   path, so a record id seen on Health Connect and on HealthKit stays two summaries. The path shape is unchanged.
8. **Photos are always plain JPEG or WebP (mandatory, user decision 2026-12-10).** Before any progress photo or
   avatar upload the phone re-saves the picked image as one plain JPEG or WebP. Motion photos (MPF / MPO) and
   Ultra HDR gain-map JPEGs carry a second image after the first one's end and are refused with
   `file_has_hidden_content`; the server never accepts them. HEIC is converted the same way (§11).
9. **`403 premium_required`** on a sync write (a 4th custom routine; only while `plans.limits_enabled` is on, D-24): keep the item on
   the phone, say the account has no room for it, and try again when the app next opens or after a routine is
   deleted. The same goes for 422 `too_large` on `routines` (the 200 cap while the limits are off). The phone has
   no upgrade screen until real payments exist.
10. **Restoring an account (2026-12-15).** The phone reads the account once after each log-in: new reads,
   C10 and C11 above, the whole food and water logs (§10), `updated_at` on routines, meals, water and measurements
   (§20). The phone stops sending C2, C4, C5 and C7 (reasons in §4.1); the endpoints stay. Nothing else it sends or
   reads changes.
11. **After the server is restored from a backup, phones send their data again (user decision 2026-12-16).**
   `Me.restored_at` (ISO 8601 UTC time, or null) is when the server was last restored from a backup with this
   account in it; null: never. It is in `GET /v1/me` and in the `user` of every log-in answer. The phone keeps the
   last value it saw, as it is, and compares it only for equality. **A different, non-null value means "restored
   since":** the account may lack what the phone had sent, so in the read after this log-in, what the phone knows
   and the account lacks is **sent again**, not removed. Store the new value only once that read has been
   finished, so an app closed in between still knows. A restore signs everyone out, so every phone logs in and sees
   it. Phones that ignore the field behave as before.
   - The account's switches are right after a restore (a switch turned off stays off); with no live database to
     compare with, both are off for everyone and the phone asks again.
   - Sending again counts toward the daily limits (§4.4: 429 with `Retry-After`), so a long history takes days.
   - **What can come back:** something deleted after the backup was made is in the account again, and returns to
     the phone, unless the phone still knows of the delete and sends it again. Something another phone had removed
     can come back from a phone that still has it.
12. **A progress photo has the phone's `client_uuid` (2026-12-16),** like a workout: required when starting an
   upload, returned in `ProgressPhoto`, and the id `DELETE /v1/progress-photos/{client_uuid}` takes (before, it
   took the server's `id`; an `id` sent there now deletes nothing and is still 204). A start may be repeated at
   any time, also days later, to learn whether the photo arrived (§11). Photos kept before this have
   `client_uuid` = `id`.

13. **Own exercises and foods (2026-12-24).** Wherever a
   catalogue exercise key is accepted (C1, C2, routines, favourites) the phone may send `custom:<client_uuid>` of
   one of the person's own exercises (§7a); wherever a food id is accepted in the food log, `custom:<client_uuid>`
   of an own food (§10a). The own items sync first (PUT before any workout, routine or meal that names them): one
   the server doesn't know → 422 on that `exercise_id` / `food_id`. Phones that send neither behave as before.
14. **Supersets (2026-12-28).** Each exercise of a workout (C1) and of a custom routine (§7) may carry
   `superset`: an int 1–50, or null / missing (no superset). Exercises of one workout or routine with the same
   number are one superset, done back to back with the rest after the round. The phone keeps 2–3 members next to
   each other; the server only checks the range (0 or 51 → 422 on `exercises[i].superset`) and stores it as sent,
   never refusing a workout over the grouping. It comes back on every read (`Workout`, `CustomRoutine`, the
   restore reads and the export), null when none. Phones that don't send it behave as before; C2 keeps each
   exercise's superset as C1 stored it.

Nothing else changes: same paths (under the `/api` base URL), same Idempotency-Key values, same payloads, same
status semantics.

---

## 5. Me, profile, settings (`users.py`)

| Method | Path | Auth | Request → Response | Notes |
|---|---|---|---|---|
| GET | `/v1/me` | U | → 200 `Me` `{id, email, email_verified, has_password, role, plan, status, profile, goals, settings, restored_at}` | also the admin's `auth.verify()` (FEATURES.md) |
| PATCH | `/v1/me/profile` | U | partial `Profile` → 200 `Profile` | name, dob (18+), height (50–272 cm), gender (`male`/`female`/`prefer_not_to_say`, or null; kept as answered (onboarding.json); formulas use only male/female and treat the rest as not known), anatomical_model, units (`kg`/`lb`). Unknown fields → 422 |
| PUT | `/v1/me/goals` | U | `Goals` (onboarding answers) → 200 `Goals` | each of `equipment_ids` must be catalogue equipment, else 422 on `equipment_ids[i]`. Write limit 120 / min |
| PUT | `/v1/me/settings` | U | partial `{theme, language, hr_to_account, activity_to_account, water_target_glasses (1–60 or null: the app's suggestion), saved_muscles: [muscle_id] (at most 200, replaces the list), meal_plans: {plan_id: {meal_id: PlanMeal}} (replaces all; at most 50 plans of 40 meals; `PlanMeal {servings 0.5–4, items: [{food_id, portion_id, quantity}], slot?, name?}`: a changed meal, an own meal with its `slot`, or a removed one without items), saved_programs: [program_id] (at most 200, replaces the list), program_days: {program_id: {mon…sun: routine_id}} (replaces all; at most 50 programs; a day left out is a rest day)}` → 200 `Settings` | C8; `activity_to_account` is the activity switch (§9), with the same consent and delete rules |
| PUT | `/v1/me/active-program` | U | `ActiveProgram {program_id: key|null}` → 200 `ActiveProgram` | unknown program → 422 on `program_id`; a premium program on the free plan → 403 `premium_required` while `plans.limits_enabled` is on (D-24). `Profile.active_program_id` shows it |
| PUT | `/v1/me/avatar` | U | the image file as the body → 200 `Upload` (`ready`) | checked before the answer (ARCHITECTURE §11a), up to `uploads.photo_max_mb`. Refused: 422 `file_type_not_allowed`, `file_too_large`, `file_unreadable`, `file_has_hidden_content`; 413 over 5 MB; 503 `upload_failed` (send it again) or `unavailable` (busy, `Retry-After`). The photo sent last wins; 20 / hour, shared with progress photos |
| POST | `/v1/me/avatar/uploads` | U | `UploadRequest {content_type: image/jpeg|image/png|image/webp, size}` → 201 `Upload` (presigned PUT) | **installed apps only** (pending.md); **no file name** is taken: only the file's bytes decide its type (ARCHITECTURE §11a). `size` ≤ 5 MB. 20 / hour per user, counted once the request is valid. A new start cancels the person's earlier avatar uploads (their `complete` and `GET /v1/uploads/{id}` are then 404), so the photo chosen last wins. Then PUT the file, then `POST /v1/uploads/{id}/complete`; when `ready`, `Profile.avatar_url` (5-minute link) shows it, re-encoded to 512 px WebP |
| DELETE | `/v1/me/avatar` | U | → 204 | deletes the stored file too, and every avatar upload still running: its `complete` and `GET /v1/uploads/{id}` are then 404, and it can't set the photo afterwards |
| GET | `/v1/me/consents` / POST `/v1/me/consents` | U | GET → 200 `{items: [Consent]}`; POST `{kind, version}` → 201 `Consent` `{kind, version, accepted_at, withdrawn_at}` | DPDP notice versions |

---

## 6. Catalogue, read only (`catalog.py`, `muscles.py`, `exercises.py`, `equipment.py`)

All: auth P (catalogue is public content; premium content is marked, not hidden), `ETag`, cached. English only (user, 2026-12-23): `Accept-Language` is ignored.
Drafts and archived rows are never returned.

Built in phase 2. Every read answers with `ETag` and `Cache-Control: public, max-age=300`
(`Vary: Accept-Encoding`); a caller that sends `Accept-Encoding: gzip` gets the body gzipped
(`Content-Encoding: gzip`; the snapshot: 147 KB → 23 KB), others get plain JSON with the same ETag. Only these
reads are compressed: their bodies hold no secret and echo nothing the caller sent (BREACH).
`If-None-Match` with the same tag → **304** with no body (`*` is not a match). The tag is derived from the
answers' format (raised when a field is added or removed), the catalogue version, the path and the **validated** filters and page, so a new seed or admin publish
changes every tag at once and unknown query parameters are ignored. Responses are cached in Redis (gzipped) by the
same key, except free-text searches (`q=`). Ids in paths and filters (`muscle`, `group`, `equipment`, `category`, `level`)
are snake_case keys of at most 64 characters and `q` can't contain NUL; anything else → 422. A cursor is at most
7 digits of offset. Rate limit: 300 / min per IP (ARCHITECTURE §9 "other reads"). Pg lists here take `limit` up to 500
(ARCHITECTURE §14) and return `total`; `cursor` is opaque. An unknown id → 404 `not_found`.

Filters: `muscle` = any role; `group` = a **primary** muscle in that muscle group; `category` = the exercise's own
category (`chest`, `biceps`, …); `type` = `compound|isolation|stretching|cardio`; `q` = substring of the name or
close to a word in it (pg_trgm `word_similarity` ≥ 0.4, so "bensh press" finds bench press), best match first.
Muscles: `q` over display name and common name; `view` = muscles visible from that side; muscles of a
muscle group an admin deleted are hidden (lists, detail, snapshot). Lists without `q` keep the seed files' order
(`position`, DECISIONS D-22; rows made in the admin come last); a muscle's exercises are primary first, then in
that order. An exercise's `muscles` and `primary_muscles` keep the mapping's order. **Not built yet:** `popular=` (needs logged workouts and
the cron job; phase 3 or later).

| Method | Path | Request → Response | Notes |
|---|---|---|---|
| GET | `/v1/muscle-groups` | → 200 `[MuscleGroup]` | |
| GET | `/v1/muscles` | `?group=&q=&view=` → 200 Pg `[Muscle]` | spec §23 |
| GET | `/v1/muscles/{muscle_id}` | → 200 `Muscle` (with related ids) | spec §23 |
| GET | `/v1/muscles/{muscle_id}/exercises` | `?role=primary|secondary` → 200 Pg `[ExerciseCard + role]` | spec §23, §10 |
| GET | `/v1/exercises` | `?q=&muscle=&group=&equipment=&difficulty=&category=&type=&popular=` → 200 Pg `[ExerciseCard]` | spec §23, §10 filters |
| GET | `/v1/exercises/search` | `?q=` → 200 Pg `[ExerciseCard]` | spec §23 (same engine as `?q=`) |
| GET | `/v1/exercises/{exercise_id}` | → 200 `Exercise` (instructions, muscles by role, equipment, media slots, similar ids) | spec §11 |
| GET | `/v1/exercises/{exercise_id}/video` | → **302** to a presigned GET of the exercise's current video (`video/mp4`, valid 15 min), `Cache-Control: public, max-age=300`; 404 `not_found` when the exercise isn't published or has no ready video | the snapshot's `media` (built 2026-12-29); its `v` query value is ignored (it only makes each upload a new URL) |
| GET | `/v1/equipment` | → 200 `[Equipment]` | |
| GET | `/v1/workout-categories` | → 200 `[WorkoutCategory]` | spec §12 |
| GET | `/v1/catalog` | → 200 `CatalogSnapshot` | the whole published catalogue, shaped like the phone's bundled seed files (below); built 2026-12-12 |
| GET | `/v1/meta/catalog` | → 200 `{catalog_version, updated_at}` | phone checks this before refreshing its bundled copy; `Cache-Control: public, max-age=60` |

**The snapshot, `GET /v1/catalog`** (user decision 2026-12-12, DECISIONS D-22): the phone fetches the body data
in one request instead of reading its bundled JSON. Each list is the seed file of the same name, field for
field (`muscles.json`, `muscle_groups.json`, `exercises.json`, `exercise_muscles.json`, `equipment.json`,
`workout_categories.json`). A contract test builds it from a fresh seed and compares it with those files
(`tests/contract/test_catalog_snapshot.py`). It is English only: a `lang` query parameter or `Accept-Language`
is ignored and `lang` in the body is always `en`. Only
published, unarchived exercises and their mapping rows are in it; muscle groups an admin deleted, and their
muscles and mapping rows, are not. **Order:** every list is in its file's order (each row's `position`, written
by the seed; muscle groups by `order`), so the contract test compares the lists as they are. Exercises made in
the admin come after the seeded ones; a mapping saved in the admin keeps the order it was sent (primary, then
secondary) and moves to the end of the mapping list. Intended differences from the files:
- **Media.** `media` is the exercise's video as a link relative to the API's origin,
  `/api/v1/exercises/{exercise_id}/video?v={version}` (`version` = the video file's version, so a new upload is
  a new URL), when its video slot is `ready`; else null. Removing or uploading a video bumps the catalogue
  version, so the snapshot's ETag changes. `thumbnail` stays null (the phone shows its own pictures);
  `media_status` follows the admin's media slots (`ready`, `failed` or `pending`).
- **Wrapper.** The lists sit in one object with `catalog_version` (the same number as `/v1/meta/catalog`) and
  `lang` (always `en`; the phone checks it).

`popular` = most-logged exercises across all users in the last 30 days (spec §10 "Popular exercises"), computed by
cron; until there is enough data it returns the curated order.

---

## 7. Programs, routines, favourites (`programs.py`, `exercises.py`)

| Method | Path | Auth | Request → Response | Notes |
|---|---|---|---|---|
| GET | `/v1/programs` | P | `?category=&level=&access=` → 200 Pg `[ProgramCard]` | premium programs listed with `access: premium` |
| GET | `/v1/programs/{program_id}` | P / U★ | → 200 `Program` (routines, schedule) | while `plans.limits_enabled` is on, a premium program body needs U★ (spec §26 "limited plans"): no token → 401 `unauthenticated`, free plan → 403 `premium_required`. Off (default, D-24): public, like a free one. A premium body is always sent `Cache-Control: private`, so that no shared cache still serves it after the limits go on |
| GET | `/v1/me/routines` | U | → 200 `[CustomRoutine]` | custom routines (export `routines`), newest first by `created_at`, which keeps the offset the phone sent (like `Workout.started_at`) |
| PUT | `/v1/me/routines/{client_id}` | U | `RoutineUpload {name, focus, estimated_minutes, days: [mon…sun], source_routine_id?, created_at?, exercises: [{exercise_id, sets, reps, rest_s, notes?, kg?, superset? (1–50)}]}` → **201** `CustomRoutine` when new, **200** when replaced | create-or-replace by the phone's id (same pattern as C1; `client_id` printable ASCII, ≤ 64, no `/`). Unknown exercise → 422 on `exercises[i].exercise_id`. **Free plan: 3 custom routines** (D-19) while `plans.limits_enabled` is on: a 4th → 403 `premium_required`. Off (default, D-24): up to 200 for anyone, then 422 on `routines` `too_large {max}`. Replacing one always works |
| DELETE | `/v1/me/routines/{client_id}` | U | → 204 (also when gone) | |
| GET | `/v1/me/favorites` | U | → 200 `[exercise_id]` | catalogue keys and `custom:<uuid>` of own exercises, most recently added first |
| PUT | `/v1/me/favorites/{exercise_id}` | U | → 204 | idempotent. A catalogue key or `custom:<uuid>` (§7a). An id not in the catalogue, or an own exercise the person doesn't have (or deleted) → 422 on `exercise_id` (a sync route never 404s) |
| DELETE | `/v1/me/favorites/{exercise_id}` | U | → 204 | |

Routine exercises (`RoutineUpload.exercises[].exercise_id`) also take `custom:<uuid>` (§7a).

### 7a. Own exercises (`own_items.py`, 2026-12-24)

Exercises a person adds for themselves. Private (owner only), never in the catalogue, the snapshot or anyone
else's lists. Each is named everywhere by **`custom:<client_uuid>`** (lowercase uuid): in workouts, sets, routines,
favourites, progress (`StrengthSeries.exercise_id`, `PersonalRecord.exercise_id`) and the export. Progress and
recovery count them through the muscles the person chose (primary 100%, secondary 50%, like the catalogue).

| Method | Path | Auth | Request → Response | Notes |
|---|---|---|---|---|
| GET | `/v1/me/exercises` | U | → 200 `[OwnExercise]` | oldest first; capped (`own_items.max_exercises`), so not paged. Includes deleted ones a workout or routine still names (`deleted: true`), so old workouts can show their name |
| PUT | `/v1/me/exercises/{client_uuid}` | U | `OwnExerciseUpload` → **201** `OwnExercise` when new, **200** when replaced | create-or-replace by the phone's uuid. Unknown equipment / muscle → 422 on `equipment_id` / `primary_muscle_id` / `secondary_muscle_ids[i]`; a muscle twice (also primary as secondary) → 422 `field_invalid` on `secondary_muscle_ids`. More than `own_items.max_exercises` (100) kept → 422 on `exercises` `too_large {max}`; replacing a kept one always works. A deleted one sent again comes back. A changed type or muscles counts again in progress (records are rebuilt) |
| DELETE | `/v1/me/exercises/{client_uuid}` | U | → 204 (also when gone) | one no workout or routine names is erased; one still named is hidden (`deleted: true`, unfavourited, can't be newly favourited) and still counted in those workouts; the nightly purge erases it once nothing names it |

```text
OwnExerciseUpload {
  name:                 string 1–80 (trimmed)
  equipment_id:         an equipment key (GET /v1/equipment)
  exercise_type:        compound | isolation | stretching | cardio   (as the catalogue's `type`)
  unit:                 reps | time            // time: the set's `reps` is seconds, as for timed catalogue ones
  primary_muscle_id:    a muscle key (GET /v1/muscles)
  secondary_muscle_ids: [muscle key] ≤10, no repeats, not the primary
}
```

---

---

## 8. Imports and heart rate

C5, C6, C7, C9, C10, C11 above, plus:

| Method | Path | Auth | Request → Response | Notes |
|---|---|---|---|---|
| GET | `/v1/me/heart-rate` | U | Pg → `[HeartRateSummary]` | newest first (when the server first stored it), keyset, no `total`. Empty while the switch is off (off deletes them) |

---

## 9. Activity and health connections (activity spec §7; `activity.py`)

Built in phase 4b. **DECISIONS D-8 option A** (decided 2026-12-10): the server keeps **only daily totals and
sessions**, never the health app's raw records, and only while the person's **"Save activity to your account"**
switch is on (`activity_to_account` in `PUT /v1/me/settings`, default off, like heart rate). While it is off,
`POST /v1/activity/sync` and `PUT /v1/health-connections/{platform}` → 422 `activity_sync_off`. Turning it on
records the consent (`user_consents` kind `activity`, notice version `ACTIVITY_NOTICE_VERSION`, the time);
turning it off withdraws that consent and deletes every day total, session and connection (goals stay), in the
same transaction; an upload in flight finishes first and goes too. Kept until the person deletes it (or the
account). Goals are the person's own settings: they work with the switch off.

| Method | Path | Auth | Request → Response | Notes |
|---|---|---|---|---|
| POST | `/v1/activity/sync` | U | `ActivitySync` (below) → 200 `ActivitySyncResult` `{accepted, unchanged, deleted, rejected: [{kind: day|session, index, code}]}` | Identity: a day total is (person, `day`, `metric`), a session (person, `platform`, `source_record_id`); a repeat replaces (last upload wins, also across platforms for a day total), so the same body twice stores nothing new (`accepted` 0) and needs no `Idempotency-Key`. Within one body the last copy wins. **Deletions** (user decision 2026-12-10): a `DayTotal` with `value: null` deletes that (day, metric) row if this platform sent it; `deleted_sessions` deletes those sessions of this platform (one DELETE, the caller's rows only; an unknown or another person's id deletes nothing); `deleted` counts the rows removed; deletions need no permission. **Bad rows are rejected one by one** (user decision 2026-12-10): a row outside the ranges below → `rejected` `out_of_range`; a type not in the platform's `granted_types` (or a platform not connected) → `rejected` `not_granted`; the other rows are stored. 422 `validation_failed` only for a malformed body (wrong types, unknown platform/metric/unit/type, a unit that doesn't fit the metric, a bad record id, too many rows). Counts once toward the 500 / day health cap (`health_day`), and only when something is stored or deleted. **At most 1,000 new sessions per person in any 24 h** (updates don't count): a sync that would pass it → 429 `rate_limited` + `Retry-After` and nothing from that sync is stored, so a first multi-year import may take a few days |
| GET | `/v1/activity/sync/status` | U | → 200 `{platforms: [ConnectedHealthSource]}` | `last_sync_at` = the last accepted sync from that platform |
| GET | `/v1/activity/daily-summary` | U | `?day=YYYY-MM-DD` → 200 `DailySummary` | the person's local day; a field is null when there is no data — never 0 |
| GET | `/v1/activity/weekly-summary` | U | `?week_start=YYYY-MM-DD` → 200 `ActivityPeriod` | seven local days from `week_start` (any weekday: the phone picks where its week starts) |
| GET | `/v1/activity/monthly-summary` | U | `?month=YYYY-MM` → 200 `ActivityPeriod` | every day of the month (activity spec §8 monthly charts) |
| GET | `/v1/activity/sessions` | U | `?type=&from=&to=` Pg → `[ActivitySession]` | newest first (`started_at`, then `id`), keyset, no `total`; `from` inclusive, `to` exclusive, ISO 8601 with offset |
| GET | `/v1/activity/goals` | U | → 200 `{items: [ActivityGoal]}` | newest first, active and inactive |
| POST | `/v1/activity/goals` | U | `{metric: steps|active_minutes, period: daily|weekly, target}` → **201** `ActivityGoal` when new, **200** when it replaced the active goal's target | one active goal per (metric, period), so a repeat is harmless: no `Idempotency-Key` needed (ARCHITECTURE §8) |
| PATCH | `/v1/activity/goals/{goal_id}` | U | `{target?, active?}` → 200 `ActivityGoal` | 404 if not the caller's; 409 `conflict` (`details.active`) when turning one on while another for the same metric and period is active |
| GET | `/v1/health-connections` | U | → 200 `{items: [ConnectedHealthSource]}` | |
| PUT | `/v1/health-connections/{platform}` | U | `{granted_types: [...]}` → 200 `ConnectedHealthSource` | records what the person allowed in the health app (new: the spec lists GET/DELETE only, but uploads are checked against it; ARCHITECTURE §18). Replaces the list; status `connected` |
| DELETE | `/v1/health-connections/{source_id}` | U | `?delete_data=true|false` → 204 | activity spec §10.6. `{source_id}` is the connection's `id` (a UUID from `GET /v1/health-connections`), not the platform name used by PUT. **204 also when it is already gone or not the caller's** (a repeat is safe; nothing happens to another person's). A sync in flight from that platform finishes first, then is deleted too. `false` (default): status `disconnected`, `granted_types` emptied, data kept, nothing more accepted from it. `true`: also deletes that platform's day totals and sessions and the connection itself; goals stay |
| DELETE | `/v1/activity/imported-data` | U | → 204 (also when there is none) | activity spec §10.7: every day total and session; goals and connections stay |

Not built: `GET /v1/activity/records` (option A stores no records; the monthly summary serves the charts).

```text
ActivitySync {
  platform:  health_connect | healthkit
  days:      [DayTotal] ≤1000              // e.g. 6 metrics × 166 days
  sessions:  [SessionUpload] ≤200
  deleted_sessions: [source_record_id] ≤200   // sessions deleted on the phone
}
DayTotal {
  day:       YYYY-MM-DD                    // the person's local day; [2000-01-01, 2100-01-01), not after tomorrow (UTC)
  metric:    steps | distance | active_energy | exercise_duration | sleep_duration
  unit:      count | m | km | mi | kcal | kJ | s | min | h   // must fit the metric (table below)
  value:     number ≥0 | null              // the platform's total for the day; 0 is a real zero;
                                           // null = no data now (deleted on the phone): deletes the stored row
}
SessionUpload {
  source_record_id: string               // the health app's record id: 1–255 printable ASCII, no space or `/`
  type:             walking | running | cycling | other   // strength workouts go to C9, not here
  started_at:       ISO 8601 with offset   // the offset decides the session's local day; ≤ now + 24 h
  duration_s:       int 1–86400
  distance_m:       number 0–500000 | null // null = the platform gave none
  active_energy_kcal: number 0–20000 | null
  source_app:       string ≤120 | null     // "Recorded by", as the platform names it
}
```

| Metric | Units the phone may send | Stored as (summary field) | Most in one day | Needs in `granted_types` |
|---|---|---|---|---|
| `steps` | `count` (whole numbers) | count (`steps`) | 200 000 | `steps_read` |
| `distance` | `m`, `km`, `mi` (1 mi = 1609.344 m) | m (`distance_m`) | 500 000 m | `distance_read` |
| `active_energy` | `kcal`, `kJ` (1 kcal = 4.184 kJ) | kcal (`active_energy_kcal`; active energy, not total daily energy) | 20 000 kcal | `active_energy_read` |
| `exercise_duration` | `s`, `min`, `h` | min (`active_minutes`) | 1440 min | `exercise_duration_read` |
| `sleep_duration` | `s`, `min`, `h` | min (`sleep_minutes`) | 1440 min | `sleep_read` |
| sessions | — | as sent | — | `workouts_read` |

Converted values and session numbers are rounded to 0.01 (half up). A value over the day's most, a negative one, a
fraction of a step, a day or start time out of range → that row comes back in `rejected` as `out_of_range`; a unit
that doesn't fit the metric → 422 `field_invalid` on that row's field (`days[3].unit`). Goal targets: 1 to
the daily most (steps 200 000, active minutes 1440), seven times that for weekly; over it → 422 `too_large`
`{max}` on `target`.

**Summaries.** A day's totals are the stored day totals (the platform already added them up, across its own
sources). Sessions count on the local day of `started_at` in the offset the phone sent, so the same moment can be
Sunday for a UTC phone and Monday for an IST one. A session that is the same health record as an imported workout
(C9: same platform and record id) is left out of `session_count` / `session_minutes`: it is already in History
(activity spec §9). `active_minutes` is only the platform's exercise time; imported workouts are never added to it.
A weekly or monthly total is the sum over the days that have data, null when none has.

**Flutter contract.** The Activity tab is built, and the phone sends 1 to 3 in its account sync. What the phone must do:

1. **Switch first.** Show "Save activity to your account" (off by default) and send `PUT /v1/me/settings
   {activity_to_account: true}` before anything else here; until then the Activity tab works from the health app
   on the phone only. Turning it off on the phone sends `false`; the server deletes its copy (goals stay).
2. **Connect, then sync.** After the health app's permission screen, send `PUT /v1/health-connections/{platform}`
   with the ids it allowed (`HealthSource.granted()` → wearables.json data type ids; the new ones above go to
   content-curator). Send it again whenever the allowed set changes (also on app start, since the person can
   change it in the health app). On iPhone, where reads can't be checked, send what was requested.
3. **What to send.** For each local day the phone has read (the last few days on every sync; a first sync up to
   the lookback it shows), one `DayTotal` per metric **that has data**: a metric with no records is left out (never
   sent as 0); a real zero is sent as 0. Use the platform's daily aggregate (Health Connect `aggregate`, HealthKit
   statistics), which already removes overlaps between a phone and a watch. Finished sessions of type walking,
   running, cycling or other go in `sessions` with their record id and local offset; strength-training sessions
   stay imports (C9). Keep the platform's checkpoints on the phone (there is no server cursor).
   - **Deletions:** a day whose data was deleted on the phone (it had a value, now none) → send it with
     `value: null`; a session deleted on the phone (the platform's changes API reports it) → its record id in
     `deleted_sessions`.
   - **Steps:** read them with `getHealthIntervalDataFromTypes` (or the platform aggregate), **never**
     `getTotalStepsInInterval`, which answers 0 when there is no data.
   - **`exercise_duration` on Health Connect:** there is no daily aggregate; sum that day's exercise sessions on the
     phone. On Android this needs the same permission as `workouts_read`.
   - **Session `active_energy_kcal`:** on Android send null unless it is read from `ACTIVE_ENERGY_BURNED` over the
     session's time. Health Connect's `totalEnergyBurned` is total energy, not active.
   - **First import:** at most 1,000 new sessions per day are accepted (429 after), so a multi-year history fills in
     over a few days; send the newest first.
4. **Answers.** 200 → read `accepted` / `unchanged` / `deleted`; drop rows listed in `rejected` by `index`
   (`not_granted`: stop sending that type until it is allowed again; `out_of_range`: a bad reading, don't resend). 422 `activity_sync_off` → the switch is off on the server: turn it on (1)
   or stop. 422 `validation_failed` → a bug; don't retry the same body. 429 / 5xx / offline → retry later (the
   sync is safe to repeat). Batch at most 1000 day totals and 200 sessions per call.
5. **Reads on a second phone.** `GET /v1/activity/weekly-summary` / `monthly-summary` / `daily-summary` for
   charts, `GET /v1/activity/sessions` for history, `GET /v1/activity/sync/status` for "last checked" and the
   permission state. Show null as "no data", never 0, and label energy as an estimate with its source.
6. **Disconnect.** "Disconnect" → `DELETE /v1/health-connections/{id}` with the connection's `id` from
   `GET /v1/health-connections` (a UUID, not the platform name); `delete_data=true` when the person also asks to
   delete what was saved; 204 also on a repeat; "Delete imported activity" → `DELETE /v1/activity/imported-data`.

---

## 10. Nutrition (`nutrition.py`)

| Method | Path | Auth | Request → Response | Notes |
|---|---|---|---|---|
| GET | `/v1/nutrition/foods` | P | `?q=&diet=&category=` Pg → `[Food]` (per 100 g, portions, `estimate: true`) | spec §23. `diet` = one diet tag (`veg`, `vegan`, `egg`, `non_veg`); `q` over the name (typos allowed) |
| GET | `/v1/nutrition/foods/{food_id}` | P | → 200 `Food` | |
| GET | `/v1/nutrition/meal-plans` | P / U★ | → 200 `[MealPlan]` (sample days, labelled) | "Personalized nutrition" is Premium (spec §26); which parts are free: D-19. Phase 2: the sample days are public (D-19 proposal); personalised plans aren't built |
| GET | `/v1/nutrition/meals` | U | `?date=` or `?from=&to=` (inclusive, ≤ 31 days) → 200 `MealList {items: [Meal], day_totals: [DayTotals], estimate}` | by day, then logging order. Only one of `from` and `to` → 422 on `date`. **Without any date** (2026-12-15) → 200 Pg `{items: [Meal], next_cursor}`: the whole log, newest day first (within a day the order is stable but has no meaning; sort by `logged_at`), no `day_totals` because a page can end inside a day. `cursor` and a valid `limit` only count without dates; an invalid `limit` is refused (422) with dates too. Amounts are estimates in both |
| POST | `/v1/nutrition/meals` | U | `MealUpload {client_id, eaten_on, meal, food_id, portion_id, quantity, logged_at?}` → **201** `Meal` | spec §23 example. **IK** (required): the same key with another body within 24 h → 422 `idempotency_key_reused`. A replay with the same key and body → the first answer's status (201) with the entry as stored now, nothing written; a `client_id` already logged under another key → **200** with the entry as stored (unchanged; edits go through PUT). `quantity` = units of the portion (grams for the `g` portion), ≤ 1000 and ≤ 10 kg in all. Unknown food or portion → 422 on `food_id` / `portion_id`. At most 200 new entries per person in any 24 h (`food_day`, 429). Amounts are worked out when saved, from the food as it is then |
| PUT | `/v1/nutrition/meals/{client_id}` | U | `MealEdit` (the POST body without `client_id`) → 200 `Meal`, **201** if it didn't exist | edit quantity / portion / meal; recomputes the amounts |
| DELETE | `/v1/nutrition/meals/{client_id}` | U | → 204 | |
| GET | `/v1/nutrition/water` | U | `?from=&to=` (inclusive, ≤ 366 days) → 200 `[WaterDay]` | days with a log, oldest first. Only one of them → 422 on `date`. **Without dates** (2026-12-15) → 200 Pg `{items: [WaterDay], next_cursor}`: the whole log, newest day first. An invalid `limit` is refused (422) with dates too |
| PUT | `/v1/nutrition/water/{day}` | U | `WaterUpdate {glass_ml: 50–1000, glasses: 0–40}` → 200 `WaterDay` | the day's whole count (last write wins) |
| GET | `/v1/nutrition/summary` | U | `?date=` → 200 `NutritionSummary` | spec §16 daily summary; estimates |

A food log entry's `food_id` may also be `custom:<client_uuid>` of an own food (§10a); its `portion_id` is then
`g` (quantity in grams) or `serving` (the food's serving; one without a serving → 422 on `portion_id`). An own
food the person doesn't have → 422 on `food_id`. The amounts are worked out when saved, from the food as it is then.

### 10a. Own foods (`own_items.py`, 2026-12-24)

Foods a person adds for themselves, labelled as their own (`own: true`; values as the person entered them, not an
estimate of ours). Private (owner only); never in the catalogue or meal plans (staff content).

| Method | Path | Auth | Request → Response | Notes |
|---|---|---|---|---|
| GET | `/v1/me/foods` | U | → 200 `[OwnFood]` | oldest first; capped (`own_items.max_foods`), so not paged. Includes deleted ones the food log still names (`deleted: true`) |
| PUT | `/v1/me/foods/{client_uuid}` | U | `OwnFoodUpload` → **201** `OwnFood` when new, **200** when replaced | create-or-replace by the phone's uuid. More than `own_items.max_foods` (200) kept → 422 on `foods` `too_large {max}`; replacing a kept one always works; a deleted one sent again comes back. Entries already logged keep their amounts |
| DELETE | `/v1/me/foods/{client_uuid}` | U | → 204 (also when gone) | one the food log doesn't name is erased; one still named is hidden (`deleted: true`; new entries can still name it, so an offline log syncs) until the nightly purge finds nothing naming it |

```text
OwnFoodUpload {
  name:     string 1–80 (trimmed)
  per_100g: {kcal 0–900, protein_g 0–100, carbs_g 0–100, fat_g 0–100}   // stored to 0.01; a label per serving
                                                                       // is converted by the phone
  serving:  {label 1–40, grams 0.01–2000} | null   // e.g. {"label": "1 bowl", "grams": 250}
}
```

---

## 11. Progress, measurements, photos (`measurements.py`, `progress.py`)

| Method | Path | Auth | Request → Response | Notes |
|---|---|---|---|---|
| GET | `/v1/progress` | U | `?range=week|month|year` (default `month` = the last 4 weeks), `?today=YYYY-MM-DD` (the person's local day; default the server's UTC day; must be within 1 day of the server's UTC day, else 422 `field_invalid` on `today`), `?strength=true` → 200 `Progress` | spec §23 example; spec §18 charts; progress.json rules. **D-19:** a range not in `plans.free_progress_ranges` (default week and month) or `strength=true` on the free plan → 403 `premium_required` while `plans.limits_enabled` is on; off (default, D-24): open to everyone. Measurements, weight history and records stay whole on the free plan |
| GET | `/v1/progress/records` | U | → 200 `[PersonalRecord]` | current records, newest first (rebuilt by the worker after each workout write); `achieved_at` is the workout's start in the offset the phone sent |
| GET | `/v1/measurements` | U | `?from=&to=` Pg → `[BodyMeasurement]` | newest first |
| POST | `/v1/measurements` | U | `MeasurementUpload {measured_on, weight_kg?, chest_cm?, waist_cm?, arm_cm?, thigh_cm?, hip_cm?}` → **201** new day / **200** updated `BodyMeasurement` | spec §23 example. Upsert by date, changing only the fields sent (null clears one); at least one value. weight 20–400 kg, tape 10–300 cm. **IK** (required, as for meals): a replay with the same key and body returns the first answer's status and the day as stored now, without writing again |
| DELETE | `/v1/measurements/{measured_on}` | U | → 204 (also when gone) | |
| PUT | `/v1/progress-photos/{client_uuid}?taken_on=YYYY-MM-DD` | U | the image file as the body → 200 `Upload` (`ready`, `result.photo_id`) | checked before the answer, with the refusals of PUT `/v1/me/avatar`; a wrong day is 422 `fields.taken_on`. `client_uuid` is the phone's own id of the photo, the same on every try: **sending it again is always safe** (a kept photo answers `ready`; a try that didn't end, staged or not, is taken over and doesn't count for the day again). The photo caps below apply; deleting the photo while it is checked wins (503 `upload_failed`) |
| POST | `/v1/progress-photos/uploads` | U | `PhotoUploadRequest {client_uuid, taken_on, content_type, size}` → **201** `Upload` for a new upload, **200** `Upload` for a photo started before | **installed apps only** (pending.md). Private; spec §18. `client_uuid` (required) is the phone's own id of the photo, the same on every try; **starting it again is always safe** (the table below). No file name (as for the avatar). 20 new uploads / hour per user (shared with the avatar); a repeat (200) counts against no photo limit. **Photo caps** (user decision 2026-12-10; avatars don't count): `limits.daily.new_photos` new photos per 24 h (default 20) → 429 `rate_limited` + `Retry-After`; `uploads.max_photos_total` kept photos (default 1000) → 422 `photo_limit_reached`. **The phone must always convert the photo to a plain JPEG or WebP before uploading**: motion photos (MPF/MPO) and Ultra HDR gain-map JPEGs carry a second image after the first one's end and are refused with `file_has_hidden_content` |
| GET | `/v1/progress-photos` | U | Pg → `[ProgressPhoto]` | newest first; URLs are 5-minute presigned, owner only |
| DELETE | `/v1/progress-photos/{client_uuid}` | U | → 204 | by the **phone's id**, not `ProgressPhoto.id`. Deletes the photo and its files, and an upload of it in any state, so the photo can't appear later. Nothing there, or another person's id → 204 and nothing happens (a sync delete, ARCHITECTURE §7.2) |
| POST | `/v1/uploads/{upload_id}/complete` | U | → 202 `Upload` (status `pending`) | shared by avatar and photos. After the hour → `expired`. Again while `pending` queues the check again (after a worker outage). The worker tries a check 3 times (10 s, then 20 s apart) when storage or the database fails, then sets `rejected` with `upload_failed` |
| GET | `/v1/uploads/{upload_id}` | U | → 200 `Upload` | poll until `ready` / `rejected` (`reason`); another person's → 404 |

**Starting a photo again** (`POST /v1/progress-photos/uploads` with a `client_uuid` sent before):

| What the server has | Answer | What the phone does |
|---|---|---|
| nothing, or an upload that ended `rejected` or `expired` | 201, `awaiting_upload`, a new upload | PUT, complete, poll |
| an upload waiting for its file | 200, `awaiting_upload`, the same `id`, a fresh link and another hour, for the type, size and day sent now | PUT (again), complete, poll |
| an upload being checked | 200, `pending`, the same `id`, no link | complete again (queues the check if it was lost), poll |
| the photo | 200, `ready`, `result.photo_id`, no link; the other fields sent are ignored | done |

The phone asks this way whenever it doesn't know: a lost answer, or 404 from `complete` or `GET /v1/uploads/{id}`
(the server forgets an upload about a day after it ends; the photo itself stays known). **Deleting:** the phone
stops its own upload of that photo, sends the DELETE and doesn't start that `client_uuid` again: ids of deleted
photos aren't kept, so a start after the delete is a new photo, like a workout sent again (ARCHITECTURE §7.2).

---

## 12. Recovery (`recovery.py`)

| Method | Path | Auth | Request → Response | Notes |
|---|---|---|---|---|
| GET | `/v1/recovery` | U | → 200 `Recovery` | progress.json recovery rules; spec §19 "label as an estimate". Only strength exercises count: stretching and cardio neither load a muscle nor restart its hours |

---

## 13. AI coach (`ai_coach.py`)

Built 2026-12-11 (phase 6, DECISIONS D-2: Groq through LangChain, behind `app/clients/ai.py`).

| Method | Path | Auth | Request → Response | Notes |
|---|---|---|---|---|
| POST | `/v1/ai-coach/chat` | U (model answer U★) | `ChatRequest` → 200 `text/event-stream`: `event: meta {conversation_id, message_id}` · `event: delta {text}` (one or more) · then `event: done {kind, tokens}` or `event: error {code}` | spec §23 example. **IK** (required). See "Chat" below. 403 `premium_required` (model answers only); 404 another person's `conversation_id`; 422 `prompt_id` `field_invalid`; 429 `coach_daily_limit`, `rate_limited` (10 model answers / min; never for a fixed reply); 503 `coach_disabled`, `coach_quota_reached` |
| GET | `/v1/ai-coach/conversations` | U | Pg → `[Conversation]` | any plan (fixed replies are saved for free users too); latest activity first (keyset on `updated_at`, id) |
| GET | `/v1/ai-coach/conversations/{id}/messages` | U | Pg → `[CoachMessage]` | any plan; newest first (keyset on `created_at`, id); another person's id → 404 |
| DELETE | `/v1/ai-coach/conversations/{id}` | U | → 204 | any plan; its messages go with it (also during an answer: the answer is then not kept, but still counted and charged); 204 also when already gone or not the caller's (nothing of anyone else's is touched) |
| GET | `/v1/ai-coach/usage` | U★ | → 200 `CoachUsage` | |

`ChatRequest {conversation_id?, message?, prompt_id?}` (`message`: 1–1000 characters after trimming, no NUL or
lone surrogate): exactly one of `message` and `prompt_id`, else 422 `body` `field_invalid`. `prompt_id` is a
coach.json `prompts` id whose label has no `{placeholder}` (`beginner_chest`, `five_day_muscle`,
`deadlift_alternatives`, `biceps_heads`, `home_no_equipment`); the server sends that label as the question. For the contextual chips (`alternatives_to`, `explain_muscle`, `adjust_plan`) the phone
sends its filled-in label as `message`. No `conversation_id` starts a new conversation, titled with the question's
first 80 characters.

**Chat** (ARCHITECTURE §16; user decisions A and B, 2026-12-11):
- Order of checks: 422 (body, `prompt_id`), then the **fixed replies** (never refused after this point), then 403 `premium_required`, 503
  `coach_disabled`, 429 `rate_limited` (10 / min), 503 `coach_quota_reached`, 404 (conversation), 429
  `coach_daily_limit`. Every refusal comes before the stream, as a normal error body.
- A **self-harm, red-flag or safety** message (coach.json groups, checked in `fixed_reply_order`: self_harm,
  red_flag, safety; first match wins) gets that group's fixed reply as one `delta`,
  then `done {kind: self_harm|red_flag|safety, tokens: 0}`. This is for **every plan, also with the coach
  switched off**: no model call, and it doesn't count against the daily cap or the budget, so an emergency reply
  is never refused, and has no per-minute limit. It is saved in a conversation like any chat; a
  `conversation_id` that is gone or another person's never gives 404 here: the reply starts a new conversation
  (the other person's is not touched). It is stored **up to `coach.fixed_replies_per_day` (default 50) per person and UTC
  day** (decision D). Past that the reply still streams, but nothing is saved: `meta {conversation_id: null,
  message_id: null}`, and the Idempotency-Key is released. **Self-harm** (decision E): the person's words are
  never stored; their message is saved with empty `content` (kind `self_harm`), a new conversation gets
  `title: null`, and only the helpline reply is kept. Matching ignores look-alike spellings: the text is NFKC-normalised, invisible format
  characters (zero-width, soft hyphen, direction marks) are removed and curly apostrophes made straight.
- Otherwise the model answers in `delta`s, then `done {kind: model, tokens}` (`tokens` = the answer's output
  tokens). If the provider fails mid-answer, or the answer can't be saved: `error {code: unavailable}` after
  what was sent. An answer without a word (a failure, or a hang-up before it) is not stored and doesn't use up
  the day's message. While an answer streams, its question shows `kind: error`; it becomes `model` once the
  answer is kept (so a stream that never ran leaves no lone question in the history).
- **`kind` labels the answer**: in `done` and in `CoachMessage`, `model` = written by the AI (the phone shows
  "AI-generated · not medical advice" on it); `self_harm` / `red_flag` / `safety` = coach.json's fixed text;
  `error` = a failed answer (and its question, which is then left out of the model's history).
- Replies are English only (user, 2026-12-23): fixed replies come from coach.json and the model is told to
  answer in English. The red-flag and safety patterns still catch Hindi and Hinglish messages.
- The answer is saved when the stream ends, also when the phone hangs up halfway (what was sent is kept, and
  counted; a hang-up before the first word counts no output tokens).
- **Idempotency-Key**: the same key and body again (within 24 h of the answer ending) replays the saved answer
  as `meta`, one `delta`, `done`/`error`, without a model call, on any plan; while the first request is still
  answering → 429 `rate_limited` (`retry_after_s` 1). The same key with another body → 422
  `idempotency_key_reused`. The key is kept only when an answer was saved: a request refused before the
  stream, an unsaved fixed reply, an answer with no word or a chat deleted during its answer frees it (the same
  request may be sent again). This is settled after every response, also when the phone hung up before the
  stream started (a model answer that never started then gives the day's message back; a fixed reply was
  already saved, so its key is kept). A server that dies mid-answer frees it within 5 minutes.

## 14. Notifications (`notifications.py`)

Built in phase 7. **DECISIONS D-3 = A** (user, 2026-12-11): the phone schedules and sends every notification itself
(notifications.json); the server only keeps the person's preferences so they follow them to a new phone. Not built
(D-3 = A): push device tokens, server-sent notifications and their read marks.

| Method | Path | Auth | Request → Response | Notes |
|---|---|---|---|---|
| GET | `/v1/notifications/preferences` | U | → 200 `SavedNotificationPrefs` | before the first PUT: the new-user defaults (`enabled: false`) with `saved: false`, and nothing is written |
| PUT | `/v1/notifications/preferences` | U | `NotificationPrefs` → 200 `SavedNotificationPrefs` (`saved: true`) | replaces the whole document (every field required, unknown fields → 422); spec §25 "allow users to disable". No `Idempotency-Key`: the person is the identity, so a repeat changes nothing. Write limit 120 / min |

**Phone:** the body is the phone's `SettingsService.notifications` map with every key filled in (`saved` is never
sent). The new-user defaults are copy_profile.json `settings_defaults.new_user.notifications` (read by the server at
start-up) with its `types_when_enabled` as the type switches, so a phone that turns notifications on for the first
time ends up with what it would have chosen anyway. **At sign-in:** GET; if `saved` is false and the phone has local
choices, PUT them (they are the person's, made before the account or offline); otherwise adopt the server's.

---

## 15. Subscriptions (`subscriptions.py`) — spec §26, "do not simulate successful payments"

Built in phase 8 (DECISIONS D-4 = A: Google Play Billing + App Store). Premium comes only from what a store's server
confirms; the phone sends the store's proof of a purchase and never a plan, status or date (every request body
refuses unknown fields: 422). Premium = a subscription with status `active`, `in_grace` or `cancelled` whose period
hasn't ended (DATA_MODEL §13); every Premium check (U★) reads it fresh, so a refund or renewal applies on the next
request. **Store test (sandbox) purchases** give Premium on dev and staging; on the live server (ENV=prod) only to
the accounts in the admin's `sandbox_purchase_accounts` list (§19, user decision 2026-12-11), e.g. the App Review
account.

| Method | Path | Auth | Request → Response | Notes |
|---|---|---|---|---|
| GET | `/v1/subscriptions/plans` | P | → 200 `[SubscriptionPlan]` | prices are shown from the store, not from us; store ids are null until set (env `PLAY_PRODUCT_IDS` / `APPSTORE_PRODUCT_IDS`, written by `make seed`) |
| GET | `/v1/subscriptions/me` | U | → 200 `Subscription` | `/v1/me`'s `plan` is the same |
| POST | `/v1/subscriptions/verify` | U | `PurchaseProof {store: google_play|app_store, product_key, purchase_token|null, signed_transaction|null}` → 200 `Subscription` | IK (a repeat with the same key and body checks again; the purchase is stored once). `purchase_token` for `google_play`, `signed_transaction` for `app_store` (422 on the missing field, or on the other store's field). Checked with the store's server API; never trusts the phone. The **store's** product counts: `product_key` is what the phone showed (a downgrade made in the store is honoured). 422 `purchase_invalid`; 409 `purchase_linked_elsewhere`; 503 `store_unavailable`. One of the person's 30 purchase checks an hour |
| POST | `/v1/subscriptions/restore` | U | `RestoreRequest {store: google_play|app_store, purchase_tokens|null, signed_transactions|null}` (1–20 of the store's kind) → 200 `Subscription | null` | "Restore purchases": links every purchase the store confirms; null when it confirms none; 409 `purchase_linked_elsewhere` when the only ones it confirms are another account's. Each distinct proof counts as one of the 30 purchase checks an hour |
| POST | `/v1/webhooks/google-play` | W | Pub/Sub push (RTDN) `{message: {data, messageId}, subscription}` → 204 | OIDC token checked (audience `PLAY_PUSH_AUDIENCE`, email `PLAY_PUSH_SERVICE_ACCOUNT`, Google's keys), else 401; dedupe by message id; 503 while the store can't be asked (Pub/Sub sends it again) |
| POST | `/v1/webhooks/app-store` | W | App Store Server Notifications V2 `{signedPayload}` → 200 | signature chain checked to Apple's root and our bundle id, else 401; dedupe by `notificationUUID` |

`purchase_token`: Google Play Billing's `purchaseToken` (the server keeps only its SHA-256). `signed_transaction`:
StoreKit 2's `jwsRepresentation`. `product_key`: `monthly` | `yearly` (subscription.json).

**One purchase, one account.** The phone sets the buyer's user id on the purchase: Apple `appAccountToken`, Google
`obfuscatedExternalAccountId` (BillingFlowParams `setObfuscatedAccountId`). A purchase naming another account is
refused with 409 `purchase_linked_elsewhere`; a purchase without one goes to the first account that verifies it.

**How notifications change a subscription.** Google SUBSCRIPTION_REVOKED and Apple REVOKE end Premium at once
(also when they arrive while the purchase is being verified). A Google voided purchase or an Apple REFUND always asks
the store first (also for a purchase no account has linked yet): Premium ends only if the store no longer grants the current period (a refund of an older renewal
leaves the paid period; a refund arriving while a verify asks the store makes it ask once more). A refunded or
revoked subscription gives Premium again only when the store reports a paid period ending later than the refunded
one (Apple: subscribed again; Google: a paused subscription resumed and paid), or, for a refund only, Apple sends
REFUND_REVERSED (revoked stays final); a Google resubscription is a new token. Any other notification applies what the store's server reports. An answer the store gave before the one a
subscription already holds is dropped, so a slow verify or reconcile never puts back an older state.

**Acknowledging a Play purchase.** The phone acknowledges it (`in_app_purchase`'s `completePurchase`) only after
`/verify` returns 200; the server never acknowledges. Google refunds a purchase not acknowledged within 3 days, so
the phone retries verify (and then `completePurchase`) on each start until it succeeds. On iOS `completePurchase`
finishes the transaction, also only after a 200.

Webhooks answer 401 `unauthenticated` when forged. Only refused calls count against a limit, 60 refused calls a
minute from one address. Google's hook checks the token first and answers 429 only to refused calls once the
minute is full: Google pushes from shared addresses that anyone's Pub/Sub subscription can use, so a genuine push
is never refused. Apple's hook answers 429 to any call from that address for the rest of the minute, before
checking the signature (Apple sends from its own addresses).

---

## 16. Data export and deletion (`privacy.py`) — spec §20, §27; DPDP

| Method | Path | Auth | Request → Response | Notes |
|---|---|---|---|---|
| POST | `/v1/me/export` | U | no body → 202 `DataExport` (`queued`) | IK (required; the same key answers the first export, or 409 `export_running` while the first request is still creating it). One running export at a time: 409 `conflict` `reason: export_running`; a running export older than 1 hour (longer than its job can run: 3 tries of 15 min) is taken as lost (failed) and a new one starts; the nightly sweep fails those too. 3 started per person in any 24 h: 429 `rate_limited` with `Retry-After` (a 409 doesn't count). If the job can't be queued: 503, and the export is `failed`. The worker builds the zip and emails `export_ready` (no link in the email). Built phase 10 |
| GET | `/v1/me/export` | U | → 200 `DataExport | null` | the person's newest export, whatever its status, exactly as `GET /v1/me/export/{export_id}` answers it (a fresh link when `ready`). For a phone that doesn't know the id: after a log-out or a reinstall, on another phone, or after a 409 `export_running`. `null` when there is none (never asked for, or its row was removed `retention.export_row_days` after it was made). Built 2026-12-16 |
| GET | `/v1/me/export/{export_id}` | U | → 200 `DataExport` | poll while `queued`/`building`. `ready`: `download_url` is a 5-minute link (GET again for a fresh one) until `expires_at` (`retention.export_file_hours`, 24 h); past it the status reads `expired`. `failed`: ask again. Another person's export → 404. Built phase 10 |
| DELETE | `/v1/me` | U | `AccountDeletionRequest {password?, google?: {code, verifier}, confirm: "DELETE"}` → 202 `AccountDeletion` | `password`, or a fresh `google` (as for `/v1/auth/google`) for an account without one (another Google account → 422 `google_other_account`). Closes the account at once: every token stops working (401), sign-in fails like an unknown email, a running export is failed, and the account's address gets the `account_deleted` notice (user decision 2026-12-12: no data in it, only the grievance contact's email to write to if it wasn't them). The data and files are erased by the worker within minutes (the nightly sweep retries one that didn't finish); the email can sign up again once the purge has run. No undo (PLAN.md milestone 6). 5 tries a minute per person (429). Wrong or missing password → 422 `fields.password` `password_wrong` / `field_required` (a wrong one counts toward the sign-in pause); while sign-in is paused for the email → 429 `rate_limited` with `Retry-After` and `params.retry_after_s`, the pause's time left: the password isn't checked, so a stolen session can't guess it and the right one doesn't extend the pause (user decision 2026-12-12; password change does the same); the last active admin → 409 `conflict` `reason: last_admin`. A store subscription that still renews doesn't block it: `store_subscription` names the store so the app tells the person to cancel there. Built phase 10 |
| DELETE | `/v1/me/auto-reps` | U | → 204 | C4 |
| DELETE | `/v1/me/imported-workouts` | U | → 204 | C5 |
| DELETE | `/v1/me/heart-rate` | U | → 204 | C7 |
| DELETE | `/v1/me/coach-chats` | U | → 204 | every coach conversation and its messages (export group `coach_chats`); idempotent (204 when none are left); nobody else's are touched. An answer streaming meanwhile is not kept (as for one conversation, §13). Built phase 10 fix round 1 |
| DELETE | `/v1/activity/imported-data` | U | → 204 | §9 |

Export content: the groups of the phone's export (sync_privacy.json `export_whitelist` / `export_fields`) that the
server holds (profile, onboarding answers, active program, workouts + sets, imported workouts, heart rate, routines, favourites, weight log, measurements, food log, water log,
coach chats, settings) plus what only the server holds. Phone-only groups (calibrations, counting settings, devices,
sync state) are not on the server, so the phone's own export stays the complete one.

The file (built phase 10, `app/services/export.py`): a zip with `workoutiq-data.json` plus the photos it names
(`photos/{taken_on}_{id}.webp`, `avatar.webp`). **Its own format** (user decision 2026-12-12): `format:
"workoutiq-server-export"`, not the phone's `workoutiq-export`, because the record shapes differ (the server writes
what it stores, e.g. `{day, kg}` where the phone writes `{date, kg}`). All of it is read in one REPEATABLE READ
transaction, so every group shows the same moment. Nothing of another person: a report names its target by type and
id only. Every group and record, top level first (`[]` = a list of these records; a contract test checks each line
against a real export, `tests/contract/test_privacy_contract.py`, and another every field path against the whitelist,
`tests/integration/test_export.py`):

```
(top-level)                    {format, exported_at, sample_data, profile, onboarding_answers, active_program_id, own_exercises, own_foods, workouts, imported_workouts, unmatched_heart_rate, progress_records, routines, favourites, saved_muscles, meal_plans, saved_programs, program_days, weight_log, measurements, food_log, water_log, coach_chats, settings, sync, progress_photos, subscription, activity, consents, sign_in_links, reports, coach_usage, staff_roles}
profile                        {email, plan, full_name, units, height_cm, date_of_birth, gender, anatomical_model, avatar_file}
onboarding_answers             {goal, experience, activity_level, days_per_week, workout_minutes, equipment_preset, equipment_ids, diet_type, diet_modifiers}   (null before onboarding)
workouts[]                     {id, client_uuid, routine_id, name, started_at, duration_s, notes, heart_rate, merged_import_id, sample_data, exercises}   (started_at in the offset the phone sent)
workouts[].heart_rate          {average_bpm, max_bpm, device}   (null without one)
workouts[].exercises[]         {exercise_id, sets, superset}
workouts[].exercises[].sets[]  {client_uuid, kg, reps, done, method, confidence, corrected, auto_reps}
imported_workouts[]            {id, source_platform, type, started_at, duration_s, recorded_by, note, duplicate_choice, overlaps_workout_id, sample_data, heart_rate}
imported_workouts[].heart_rate {average_bpm, max_bpm, device}
unmatched_heart_rate[]         {subject_kind, subject_ref, average_bpm, max_bpm, device}   (summaries whose workout or import the server doesn't hold)
progress_records[]             {exercise_id, record_type, value, kg, reps, achieved_at}   (the server's current bests, worked out from the workouts)
own_exercises[]                {id, client_uuid, name, equipment_id, exercise_type, unit, primary_muscle_id, secondary_muscle_ids, own, deleted, updated_at}   (exercise ids `custom:<uuid>` elsewhere name these)
own_exercises[].secondary_muscle_ids[]  muscle keys
own_foods[]                    {id, client_uuid, name, per_100g, serving, own, deleted, updated_at}
own_foods[].per_100g           {kcal, protein_g, carbs_g, fat_g}
own_foods[].serving            {label, grams}   (null without one)
routines[]                     {id, name, focus, estimated_minutes, days, source_routine_id, created_at, exercises}
routines[].exercises[]         {exercise_id, sets, reps, kg, rest_s, notes, superset}
favourites[]                   exercise keys
saved_muscles[]                muscle keys
meal_plans                     the person's changes and own meals: plan id → meal id → `PlanMeal` (§5)
saved_programs[]               program keys
program_days                   the days the person trains a program on: program id → weekday → routine id
weight_log[]                   {day, kg}
measurements[]                 {day, chest_cm, waist_cm, arm_cm, thigh_cm, hip_cm}
food_log[]                     {id, eaten_on, meal, food_id, portion_id, quantity, grams, kcal, protein_g, carbs_g, fat_g, logged_at}   (an own food: food_id `custom:<uuid>`, portion_id `g` or `serving`)
water_log[]                    {day, glasses, glass_ml}
coach_chats[]                  {id, title, created_at, messages}
coach_chats[].messages[]       {role, kind, content, created_at}
settings                       {theme, language, units, activity_to_account, water_target_glasses, notifications}   (notifications: the §14 preferences, null if never set)
sync                           {heart_rate_to_account}
progress_photos[]              {id, client_uuid, taken_on, width_px, height_px, file}
subscription                   {subscriptions, events}
subscription.subscriptions[]   {store, product, status, started_at, current_period_end, auto_renews, environment}
subscription.events[]          {store, event_type, received_at}
activity                       {connections, day_totals, sessions, goals}
activity.connections[]         {platform, status, granted_types, last_sync_at}
activity.day_totals[]          {day, metric, value, source_platform}
activity.sessions[]            {source_platform, id, session_type, started_at, duration_s, distance_m, active_energy_kcal, source_app}
activity.goals[]               {metric, target, period, active}
consents[]                     {kind, version, accepted_at, withdrawn_at}
sign_in_links[]                {provider, linked_at}
reports[]                      {type, status, target_type, target_id, description, platform, app_version, created_at, resolved_at}
coach_usage[]                  {day, messages, fixed_replies, tokens}
staff_roles[]                  {role, granted_at, notifications_seen_at}   (staff only: their admin role, not who granted it; empty for everyone else)
```

Stored at `exports/{user_id}/{export_id}.zip` in the private bucket (outside `users/`, so a 1-day bucket rule can
expire the prefix); the nightly purge deletes it after `retention.export_file_hours`. The build has a limit of about 15
minutes (then `failed`; ask again); an account closed or suspended while it runs gets no file and no email.

Account deletion (phase 10, `app/services/account_deletion.py`): `DELETE /v1/me` and the admin's `users.delete`
both close the account (status `deleted`, a `deletion_log` row, every refresh token ended, a running export
failed), email the `account_deleted` notice and queue `purge_account`, which deletes the `users` row (every owner
row goes with it by cascade), erases the person's report descriptions and the staff's notes on them (the reports
stay, `reporter_user_id` null; user decision 2026-12-12), deletes every object under `users/{id}/` and
`exports/{id}/` and their staging files, drops their idempotency replays, and marks the `deletion_log` row
purged. Between closing and the purge (minutes; up to the next nightly sweep if the job is lost or storage fails)
the rows still exist but nothing can read them: every token is refused and sign-in fails. Audit rows keep the actor's id as a bare number (no row to point at). Restores re-apply `deletion_log`
(docs/runbooks/restore.md).

---

## 17. Meta (`meta.py`)

| Method | Path | Auth | Response |
|---|---|---|---|
| GET | `/v1/meta/app-config` | P | `AppConfig` (§20; `Cache-Control: public, max-age=60`; the `configuration` table, defaults from `admin_demo.json app_config` until the admin saves a value; `grievance_contact` null until the admin or `python -m app.seed --set` sets it; production refuses to start while it is, D-11). **Phone:** check a workout against `limits.workout` before saving it; a workout over a limit lowered later is refused with 422 at sync (ARCHITECTURE §15) |
| GET | `/v1/meta/catalog` | P | §6 |
| GET | `/healthz`, `/readyz` | P | ok / per-dependency ok; `/readyz` is 503 only when the database or Redis fails (`migrations: fail` alone stays 200: old tasks serve a newer schema during a deploy) |

**Internal** (`internal.py`; not for the apps): our outside scheduler starts the timed jobs when the jobs run inside
the API (`JOBS_MODE=inline`, ARCHITECTURE §10.2).

| Method | Path | Auth | Response |
|---|---|---|---|
| POST | `/v1/internal/cron/{job}` | header `X-Cron-Secret` = `CRON_SECRET` (constant-time) | `job` = `reconcile_subscriptions` (hourly at :17) or `purge_expired` (nightly 21:41 UTC) → 202 `{job, queued}`; `queued: false` while that job is already queued or running (nothing new starts). 401 `unauthenticated` without the right secret; 404 `not_found` for any other job, and for every call unless `JOBS_MODE=inline` and `CRON_SECRET` is set |

---

## 18. User reports (app side)

| Method | Path | Auth | Request → Response | Notes |
|---|---|---|---|---|
| POST | `/v1/reports` | U | `{type: content_error\|bug\|coach_answer, target_type?: exercise\|food\|program, target_id?, coach_message_id?, description 1–1000, platform: android\|ios, app_version "1.4.0"}` → 201 `{id}` | IK (the same key and body answer the first id). A content error names a published catalogue item (a draft's or deleted item's key is 422, so keys can't be probed), a coach answer one of the caller's own coach answers, a bug neither (else 422 on that field). 20 saved reports in any 24 h per person (429; replays and refused reports don't count, and people behind one address don't share it). The admin Reports screen reads these. The phone has no report screen yet: D-18. Built 2026-12-11 |

---

## 19. Admin API (`admin.py` + `admin_*.py`) — every `AdminApi` method in `workoutiq-admin/src/shared/lib/api/types.ts`

All under `/v1/admin`. The admin web app reaches them through its own server-side forwarder
(`workoutiq-admin/src/server/apiProxy.ts`, ARCHITECTURE §6.3): the browser calls the admin's own `/api/v1/…`, and the
forwarder sends `Authorization: Bearer <access token>` (kept in NextAuth's encrypted cookie, never in the browser).
CSRF is checked there (`Sec-Fetch-Site` must be `same-origin` when present; writes must carry the admin's `Origin`),
so no CORS is needed for the admin; the backend's cookie + `X-CSRF-Token` mode is still accepted but unused. Every
write audited, list endpoints accept `limit` up to 500 and return `total`; the catalogue's lists also take `page` (see "Lists"). 409 `conflict` carries `details` for locked deletes and overlaps. Images are sent in one request; videos use the presigned flow
(ARCHITECTURE §11).

| AdminApi method | Method + path | Perm |
|---|---|---|
| `auth.signIn` | POST `/v1/auth/admin/login` | staff |
| `auth.signOut` | POST `/v1/auth/logout` | staff |
| `auth.verify` | GET `/v1/me` | staff |
| `lookups` | GET `/v1/admin/lookups` | `dashboard.view` |
| `dashboard.get` | GET `/v1/admin/dashboard?days=` → `DashboardData` (`days` 7, 14 (default), 30 or 90, else 422; "Dashboard" below; `recent` only with `audit.view`, else `[]`) | `dashboard.view` |
| `audit.list` | GET `/v1/admin/audit?sort=&order=` Pg (admin page `dashboard/audit`) | `audit.view` |
| `users.list` | GET `/v1/admin/users?q=&plan=&status=&role=&sort=&order=` Pg | `users.view` |
| `users.summary` | GET `/v1/admin/users/summary` → `UsersSummary` (stat tiles; "List summaries" below) | `users.view` |
| `users.get` | GET `/v1/admin/users/{user_id}` (no passwords, no health details — PLAN.md v0.9; opening it writes a `user.view` audit row, D-14 2026-12-11) | `users.view` |
| `users.activity` | GET `/v1/admin/users/{user_id}/activity?days=` → `UserActivity` (`days` 7, 14 (default) or 30, else 422; 404 unknown; not audited itself: opening the page already writes `user.view` through `users.get`; "User page" below) | `users.view` |
| `users.setRole` | PATCH `/v1/admin/users/{user_id}/role` `{role}` → `AdminUser` (admin only, else 403; not yourself, 409 `self`; "User page" below) | `users.edit` |
| `users.sendPasswordReset` | POST `/v1/admin/users/{user_id}/password-reset` → 202 (the forgot-password email; 409 `self` / `suspended` / `no_password`; a staff account needs an admin, 403; 429 within the forgot-password per-email send limits; "User page" below) | `users.edit` |
| `users.setStatus` | PATCH `/v1/admin/users/{user_id}/status` `{status}` (not yourself; not staff by non-admin) | `users.edit` |
| `users.delete` | DELETE `/v1/admin/users/{user_id}` `{typed_email}` (app users only) | `users.delete` |
| `exercises.list` | GET `/v1/admin/exercises?q=&category=&equipment=&difficulty=&type=&status=&muscle=&sort=&order=&page=` Pg (pickers search with `q`, a page at a time; each row's `media.image.status` / `media.video.status` is `ready` when that slot has a file, for the Media column) | `exercises.view` |
| `exercises.summary` | GET `/v1/admin/exercises/summary` → `ExercisesSummary` | `exercises.view` |
| `exercises.bulk` | POST `/v1/admin/exercises/bulk` `BulkRequest` → `BulkResult` ("Bulk actions" below); `delete` also needs `exercises.delete` (else 403) | `exercises.publish` |
| `exercises.exportCsv` | GET `/v1/admin/exercises/export.csv?q=&category=&equipment=&difficulty=&type=&status=&muscle=&sort=&order=` → `text/csv` ("Exercises CSV" below) | `exercises.view` |
| `exercises.importTemplate` | GET `/v1/admin/exercises/import/template.csv` → `text/csv`, the export's header and one example new row ("Exercises CSV" below) | `exercises.create` |
| `exercises.importPreview` | POST `/v1/admin/exercises/import`, the CSV file as the body → `ImportPreview` (saves nothing); also needs `exercises.edit` | `exercises.create` |
| `exercises.importApply` | POST `/v1/admin/exercises/import/{token}/apply` → `ImportCounts`; also needs `exercises.edit` | `exercises.create` |
| `exercises.get` | GET `/v1/admin/exercises/{exercise_id}` | `exercises.view` |
| `exercises.usage` | GET `/v1/admin/exercises/{exercise_id}/usage` (programs, custom-routine count, featured) | `exercises.view` |
| `exercises.create` | POST `/v1/admin/exercises` (draft) | `exercises.create` |
| `exercises.update` | PUT `/v1/admin/exercises/{exercise_id}` | `exercises.edit` |
| `exercises.publish` | POST `/v1/admin/exercises/{exercise_id}/publish` (≥1 primary muscle) | `exercises.publish` |
| `exercises.unpublish` | POST `/v1/admin/exercises/{exercise_id}/unpublish` (409 if a published program / live featured uses it) | `exercises.publish` |
| `exercises.delete` | DELETE `/v1/admin/exercises/{exercise_id}` (409 `in_use` with `details.usage` if any program or custom routine uses it, 409 `featured`; else archived) | `exercises.delete` |
| `muscles.list` | GET `/v1/admin/muscles?q=&group=` Pg → `AdminMuscle` (pickers search with `q`, a page at a time) | `muscles.view` |
| `muscles.get` | GET `/v1/admin/muscles/{muscle_id}` → `AdminMuscle` | `muscles.view` |
| `muscles.update` | PUT `/v1/admin/muscles/{muscle_id}` → `AdminMuscle` | `muscles.edit` |
| `muscles.groups` | GET `/v1/admin/muscle-groups` → every group with `custom` and `muscles` (how many muscles are in it; also in the create and rename answers) | `muscles.view` |
| `muscles.createGroup` | POST `/v1/admin/muscle-groups` | `muscles.create` |
| `muscles.renameGroup` | PATCH `/v1/admin/muscle-groups/{group_id}` | `muscles.edit` |
| `muscles.deleteGroup` | DELETE `/v1/admin/muscle-groups/{group_id}` (custom and empty only; archived) | `muscles.delete` |
| `muscles.summary` | GET `/v1/admin/muscles/summary` → `{muscle_id: {exercises}}` (how many exercises map each muscle; the admin takes mesh names from its own bundled 3D model, D-22) | `muscles.view` |
| `mapping.get` | GET `/v1/admin/mapping/{exercise_id}` | `mapping.view` |
| `mapping.save` | PUT `/v1/admin/mapping/{exercise_id}` `{primary: [], secondary: []}` | `mapping.edit` |
| (no admin method; was `mapping.exercisesFor`) | GET `/v1/admin/muscles/{muscle_id}/exercises` → every exercise id mapping the muscle. The admin stopped calling it on 2026-12-25 (its Exercises screen names the `muscle` filter with `muscles.get`); kept until its removal is decided | `mapping.view` |
| `media.list` / `get` | GET `/v1/admin/media?q=&status=&sort=&order=` (page of `MediaRow`, live exercises by name), GET `/v1/admin/media/{exercise_id}` → `MediaRow` | `media.view` |
| `media.summary` | GET `/v1/admin/media/summary` → `MediaSummary {total, images_ready, videos_ready}` (the exercises `media.list` pages, and those whose image / video slot is `ready`) | `media.view` |
| `media.upload` | PUT `/v1/admin/media/{exercise_id}/image`, the image file as the body (JPEG/PNG/WebP, up to `uploads.image_max_mb`) → `MediaRow`; refused: 422 with the `reason` codes below, 413 over 5 MB, 403 / 404 when the uploader lost access or the exercise was deleted, 503 `upload_failed`. Video: POST `/v1/admin/media/{exercise_id}/video/uploads` `{content_type, size}` → 201 `Upload` (MP4/WebM; 422 `size` over `uploads.video_max_mb`); PUT the file; POST `/v1/admin/media/uploads/{upload_id}/complete` → 202; poll GET `/v1/admin/media/uploads/{upload_id}`: `ready` with `result` `{exercise_id, kind, version}`, or `rejected` with `reason` (`file_type_not_allowed`, `file_too_large`, `file_unreadable`, `file_has_hidden_content`, `image_too_small`, `video_too_long`, `upload_failed`, `forbidden` when the uploader is no longer active staff with `media.create`, `not_found` when the exercise was deleted; a video with a codec off the list, or without a duration (a WebM recorded live), is `file_type_not_allowed` / `file_unreadable`; a video with a subtitle track or cover art is `file_unreadable`, since ffprobe won't open a decoder off the list); a refused file marks an empty slot `failed`; 503 `video_uploads_off` for a video where this server checks none (ARCHITECTURE §10.2) | `media.create` |
| `media.remove` | DELETE `/v1/admin/media/{exercise_id}/{kind}` → `MediaRow` (slot back to pending, history kept) | `media.delete` |
| `programs.list` | GET `/v1/admin/programs?q=&level=&access=&status=&sort=&order=` Pg (pickers search with `q`, a page at a time) | `programs.view` |
| `programs.summary` | GET `/v1/admin/programs/summary` → `ProgramsSummary` | `programs.view` |
| `programs.get` | GET `/v1/admin/programs/{program_id}` (every admin program answer, list rows too: each routine exercise also has the exercise's `name` and `status` draft\|published; a save may send them back, they are ignored) | `programs.view` |
| `programs.create` | POST `/v1/admin/programs` (draft; routine ids are global, a new routine sends `id: null`, a taken one is 422 `routines[N].id` `already_used`) | `programs.create` |
| `programs.update` | PUT `/v1/admin/programs/{program_id}` (a published program takes published exercises only, 409 `draft_exercise`) | `programs.edit` |
| `programs.publish` | POST `/v1/admin/programs/{program_id}/publish` (409 `draft_exercise`) | `programs.publish` |
| `programs.unpublish` | POST `/v1/admin/programs/{program_id}/unpublish` (409 `featured`) | `programs.publish` |
| `programs.delete` | DELETE `/v1/admin/programs/{program_id}` (409 `featured`; else archived) | `programs.delete` |
| `foods.list` | GET `/v1/admin/foods?q=&category=&diet=&sort=&order=` Pg (pickers search with `q`, a page at a time) | `nutrition.view` |
| `foods.summary` | GET `/v1/admin/foods/summary` → `FoodsSummary` | `nutrition.view` |
| `foods.get` | GET `/v1/admin/foods/{food_id}` | `nutrition.view` |
| `foods.create` | POST `/v1/admin/foods` | `nutrition.create` |
| `foods.update` | PUT `/v1/admin/foods/{food_id}` | `nutrition.edit` |
| `foods.delete` | DELETE `/v1/admin/foods/{food_id}` (409 while featured; else archived) | `nutrition.delete` |
| `featured.list` | GET `/v1/admin/featured` Pg → `FeaturedItem` + `item_name` (filters `slot`, `item_id`: one page answers "is this item featured?"; the server checks overlaps, so the admin never reads every entry) | `featured.view` |
| `featured.create` | POST `/v1/admin/featured` (409 `overlap`) | `featured.create` |
| `featured.update` | PUT `/v1/admin/featured/{item_id}` (409 `overlap`) | `featured.edit` |
| `featured.remove` | DELETE `/v1/admin/featured/{item_id}` → the removed entry | `featured.delete` |
| `featured.restore` | POST `/v1/admin/featured/{item_id}/restore` `FeaturedItem` (the removed entry as `featured.remove` answered it; its `id` is ignored, the path's is used) (409 `undo_clash`) | `featured.create` |
| `reports.list` | GET `/v1/admin/reports?status=&type=&sort=&order=` Pg | `reports.view` |
| `reports.summary` | GET `/v1/admin/reports/summary` → `ReportsSummary` | `reports.view` |
| `reports.get` | GET `/v1/admin/reports/{report_id}` | `reports.view` |
| `reports.setStatus` | PATCH `/v1/admin/reports/{report_id}/status` `{status, note}` (resolve needs a note) | `reports.edit` |
| `reports.saveNote` | PUT `/v1/admin/reports/{report_id}/note` | `reports.edit` |
| `subscriptions.get` | GET `/v1/admin/subscriptions?sort=&order=` (plans, premium programs, subscribers — read only; no refunds from the admin; `limit`/`cursor` page `subscribers`) | `subscriptions.view` |
| `search` | GET `/v1/admin/search?q=` → `[SearchHit]` ("Top bar" below) | `dashboard.view` |
| `notifications.list` | GET `/v1/admin/notifications?limit=&cursor=` → `NotificationsPage` ("Top bar" below) | `dashboard.view` |
| `notifications.seen` | POST `/v1/admin/notifications/seen` → 204 (all seen, now) | `dashboard.view` |
| `config.get` | GET `/v1/admin/config` → `AdminConfig` (§20): the editable values in force (read fresh) and the rules the form checks | `config.view` |
| `config.set` | PATCH `/v1/admin/config/{key}` `{value}` → `AdminConfig`. `key` ∈ `coach_enabled`, `form_check_enabled`, `maintenance_message` (≤ `maintenance_message_max_chars`), `min_app_version` (`min_app_version_pattern`), `client_names`, `limits`, `image_sizes`, `plans`, `uploads`, `coach`, `sandbox_purchase_accounts`, `retention`, `own_items` (2026-12-24), `grievance_contact` (phase 10; null refused); `value` is the key's whole value (every field of an object), strict JSON types. 422 `validation_failed` with paths under the key (`limits.workout.max_kg` `too_large {max}` / `too_small {min}`, `image_sizes.thumb_side` `too_large {max}` when not below `photo_max_side`, `client_names.admin` `too_long`; a refused character, e.g. a URL in a client name or a bidi override in the message, is `field_invalid`, text rules in ARCHITECTURE §15); unknown body fields are 422; 422 `fields.key` for `catalog_version` (seed only) and unknown keys. Saves with `updated_by`, writes an audit row (`config.set`, old and new value), applies at once in this process and within 60 s in the others. Built 2026-12-10 | `config.edit` |

Phase 9 (built 2026-12-11: people, overview, catalogue, then parts 3–4: exercise media and 3D model
versions; the 3D model versions were removed on 2026-12-12, DECISIONS D-22: the admin and the phone ship the
3D body themselves, so `anatomy.*` has no server route):
- **Lists** (user 2026-12-25: search, filters, sort and paging all on the server; the admin shows 25 rows a page)
  answer `{items, next_cursor, total}`, `total` = every row matching the filters. `limit` 1–500, **default 25**.
  `cursor` is opaque (≤ 1,000 characters) and only good for the exact query it came from: the same filters,
  `q`, `sort` and `order` (`limit` may change). Sent with anything else, or crafted, → 422 `field_invalid` on
  `cursor`. An unknown `sort` or `order` → 422 `field_invalid` on that field. Every sort ends with the row id in
  the same direction, so pages never repeat or skip a row. No "previous" cursor: the admin keeps the cursors of
  the pages it has seen. `users`, `audit`, `reports`, `subscriptions` and `notifications` page by keyset (a row
  added meanwhile never shifts a page); the catalogue's lists (`exercises`, `muscles`, `media`, `programs`,
  `foods`, `featured`) by offset (they are small).
  **Page numbers** (2026-12-25; the admin shows "1–15 of 742", 15/25/50/100 rows a page and pages 1 2 3 … 50):
  the catalogue's lists also take **`page`** (1–10,000): page N is the rows after the first (N − 1) × `limit`,
  so any page can be opened directly; a page past the end is `{items: [], next_cursor: null, total}`. `page` with
  `cursor` → 422 `field_invalid` on `page`; `page` is not part of the query a cursor belongs to, so the
  `next_cursor` of page N goes on to N + 1. The keyset lists take **no** `page` (it is ignored): they go to the
  next page or back to one seen, and show "Page X of Y" with Y = ⌈`total` / `limit`⌉ (jumping would need an
  OFFSET scan over every earlier row, slower each page; measured in the 2026-12-25 report).
  `muscles.summary` is a map, `muscle-groups` a list. Per list (filters are exact values unless noted; `q` is
  1–80 characters, part of the text, any case):

  | List | Filters | `sort` (default first) | default `order` |
  |---|---|---|---|
  | `users` | `q` (with "@": the exact email, any case; else part of the name), `plan` free\|premium, `status` active\|suspended, `role` user\|admin\|content_editor\|support, `last_active` 7d\|30d (used the app within the last 7 / 30 days)\|over_30d (more than 30 days ago, or never)\|never | `joined`, `name` (display name: the name, else the email), `email`, `plan` (free before premium), `status`, `role`, `last_active` (never first), `workouts` | `desc` |
  | `audit` | — | `when`, `who` (the staff name; unnamed first), `role` | `desc` |
  | `reports` | `status` open\|in_review\|resolved, `type` content_error\|bug\|coach_answer | `created`, `type`, `about` (the item's name; none first), `status` (open, in review, resolved), `assigned` (the assignee's name; none first) | `desc` |
  | `subscriptions` (`subscribers`) | — | `started`, `user` (display name), `product`, `store`, `renews` (the period's end while it gives access; else first), `status` | `desc` |
  | `exercises` | `q` (name), `category`, `equipment` (an equipment id it uses), `difficulty`, `type` compound\|isolation\|stretching\|cardio (`exercise_type`), `status` draft\|published, `muscle` (a muscle id it maps, either role) | `name`, `category`, `difficulty`, `status`, `updated` (never edited first) | `asc` |
  | `muscles` | `q` (name or common name), `group` (a group id) | — (by id) | — |
  | `media` | `q` (exercise name), `status` pending\|ready\|failed (either slot) | `name`, `image`, `video` (the slot's status) | `asc` |
  | `programs` | `q` (name), `level` beginner\|intermediate\|advanced, `access` free\|premium, `status` draft\|published | `name`, `days`, `level` (easiest first; none last), `access`, `routines` (count), `status` | `asc` |
  | `foods` | `q` (name), `category`, `diet` veg\|vegan\|egg\|non_veg | `name`, `category`, `kcal`, `protein`, `carbs`, `fat` (per 100 g) | `asc` |
  | `featured` | `slot` home_program\|explore_exercise\|nutrition_food, `item_id` (the featured item's id) | — (by slot, newest start first) | — |

  Text sorts follow the database's collation (en_US: letters before punctuation, any case), enum sorts their
  key, except where noted. Built 2026-12-25.
- **List summaries** (the stat tiles over a list; built 2026-12-25): `GET /v1/admin/{list}/summary`, with the
  list's own permission, real counts from one query each, every count with the list's meaning (archived rows
  never count):
  `exercises` → `ExercisesSummary {total, published, draft, media_pending}` (media_pending: neither slot has a
  file); `programs` → `ProgramsSummary {total, published, draft, premium}`; `foods` → `FoodsSummary {total, veg,
  vegan, egg, non_veg}` (a food with two tags counts in both); `users` → `UsersSummary {total, active_7d, premium,
  suspended}` (the Users list's rows, staff too; active_7d = its `last_active=7d`); `reports` → `ReportsSummary
  {open, assigned_to_me, resolved_7d}` (assigned_to_me: open or in review and assigned to the caller;
  resolved_7d: resolved within the last 7 days). `summary` is never given out as a catalogue id.
- **User page** (built 2026-12-25, user-approved privacy change: totals and a daily count only, never a workout,
  exercise, weight, heart rate or other health detail). The three routes' rows name the admin's `AdminApi` methods
  (added 2026-12-25).
  - `UserActivity {range: DateRange {days, start, end}, totals: TrainingTotals {workouts, plans_followed, active_days, minutes},
    points: [{date, value}], recent: [UserEvent]}`. Days are India days, today included, as on the dashboard;
    `points` has every day of the range, oldest first, `value` = workouts started that day (0 included).
    `workouts`, `active_days` (days with a workout) and `minutes` (the synced `duration_s` summed, rounded to the
    minute) cover the range. `plans_followed` covers **all time**: how many catalogue programs have at least one
    of the person's workouts logged from one of their routines (`routine_ref` = a program routine key, archived
    routines included); free workouts and custom routines don't count. The server keeps no record of a program
    being started, so a program the person picked but never trained from isn't counted. `days` stops at 30: a
    person's daily counts beyond a month aren't needed (review 2026-12-25). Not audited separately: the page's
    `users.get` already writes `user.view`.
  - `recent`: newest first, at most 10. `UserEvent {action, when, by: staff|self|system, who_name}`: the audit
    entries about the account (`user.suspend`, `user.restore`, `user.role`, `user.password_reset`,
    `password.reset`, `password.change`, `email.change`, `google.link`, `staff.create`…; page openings,
    `user.view`, are left out), and `sign_in` at the start of the person's current sign-in (the server keeps one
    sign-in per person, `refresh_tokens.created_at`, so only the latest; it stays until the expiry sweep; a
    password change continues the sign-in and keeps its start).
    `who_name` only names staff (as in the audit log); the person's own actions are `by: self`, unnamed.
  - `setRole`: `role` ∈ `user` (takes the staff role away), `admin`, `content_editor`, `support`. Never on
    yourself, so an active admin always remains. Every `users.*` write (status, role, reset, delete) locks the
    caller's and the target's `users` rows, then reads both roles again: the caller must still be active and
    have the permission with that fresh role (else 403), and staff-target checks use it too. So two admins
    demoting or suspending each other at once leave one active admin (the other gets 403). The same role
    again changes nothing (no audit row). Audited `user.role` with `details {from, to}`. A staff member whose
    role changes or goes is signed out at once (as on suspension); promoting an app user keeps their sign-in.
    Permissions are re-read on every request either way.
  - `sendPasswordReset`: sends the forgot-password code email (`reset_password`) to the account's own address;
    nothing of the code reaches the admin; the email says staff will never ask for the code. The per-email send
    limits of `POST /v1/auth/password/forgot` (60 s, then 5 an hour), 429 `rate_limited` over them; not its
    per-IP limit, since every staff request comes from the admin server's one address. 409 `self`
    (use forgot-password), `suspended` (a suspended account can't reset), `no_password` (Google / Apple sign-in
    only). Audited `user.password_reset` (no details).
  - Plan: no route. `plan` is derived from store subscriptions (Premium while a Play / App Store subscription
    gives access, DATA_MODEL §13), so there is nothing an admin could set; see the Subscriptions page.
- **Bulk actions** (exercises; built 2026-12-25): `POST /v1/admin/exercises/bulk` `BulkRequest {action:
  publish|unpublish|delete, ids}` (1–100 exercise ids, each once, else 422 `ids`) → 200 `BulkResult {results:
  [BulkOutcome]}`, one per id in the order sent: `BulkOutcome {id, result: done|blocked, error: ErrorBody|null}`.
  Each id runs the single action (`exercises.publish` / `unpublish` / `delete`) with all of its rules, in its own
  transaction with its own audit row (`details.via = "bulk"`), and the request makes one new catalogue version
  at the end when any id was done (not one per id): a blocked id changes nothing and doesn't stop the others (no all-or-nothing: each id's answer says exactly what happened to it). `error` is
  the body the single call would have answered (ARCHITECTURE §12, `request_id` null): 409 `conflict` with
  `details.reason` `no_primary_muscle`, `featured`, `published_programs` or `in_use` and the same `details`,
  `not_found` (unknown or deleted), `validation_failed` with `fields` (publishing an incomplete exercise).
  Permission `exercises.publish`; `delete` also needs `exercises.delete` (403 for the whole request).
- **Exercises CSV** (built 2026-12-25). Columns, in this order (the header names them; import takes any order):
  `id, name, slug, category, description, difficulty, exercise_type, equipment_ids, equipment_match,
  unlisted_equipment, starting_position, movement_steps, breathing, common_mistakes, safety, recommended_sets,
  recommended_reps, recommended_rest` (the single create / update's fields, `ExerciseInput`, after the id), then
  read-only `status, primary_muscles, secondary_muscles, image, video, updated` (image / video: the slot's
  `pending|ready|failed`; updated: the last admin edit's date or empty). List columns (`equipment_ids`,
  `movement_steps`, `common_mistakes`, `safety`, `primary_muscles`, `secondary_muscles`) hold one item per line
  in the cell (an empty cell = no items; an item can't hold a line break). UTF-8, comma-separated, RFC 4180
  quoting, CRLF line ends. A cell starting with a tab or a carriage return, or whose first non-space character is
  `=`, `+`, `-`, `@` or a full-width `＝ ＋ － ＠`, is written with a leading `'` (so a spreadsheet never runs it as a formula), and import takes that `'` off again, so export →
  edit → import gives back exactly what was exported.
  - **Export** `GET /v1/admin/exercises/export.csv` with the list's filters, `sort` and `order` (no paging): every
    matching exercise in the list's order, `Content-Disposition: attachment; filename="exercises.csv"`, streamed.
    More than 1,000 matching → 422 `fields.rows` `too_large {max: 1000}` (narrow the filters).
  - **Template** `GET /v1/admin/exercises/import/template.csv` (for "Download CSV template"; permission
    `exercises.create`, as import): the export's header (every column above, in that order) and one example new
    row (empty `id`, read-only columns empty, "Kettlebell floor press") that previews as one `create` and no
    errors. Same encoding as export; `Content-Disposition: attachment; filename="exercises-template.csv"`,
    `Cache-Control: no-store`. Reads nothing from the database.
  - **Import, step 1: preview** `POST /v1/admin/exercises/import` with the file as the body (any Content-Type;
    20 an hour per staff member, else 429). Nothing is saved. The file is judged by its bytes only (never its
    name or declared type): at most 4 MB (413 `payload_too_large` when declared larger, else 422
    `file_too_large`); a known file type (an .xlsx, a PDF, JSON, …), anything that isn't UTF-8 (a BOM is fine),
    or control characters (NUL, …; tab and line breaks are fine) → 422 `file_type_not_allowed`; a script,
    executable or archive marker (ARCHITECTURE §11a step 3) → 422 `file_has_hidden_content`; CSV that can't be
    read (a quote never closed) → 422 `file_unreadable`. Then 422 `validation_failed`: `fields["columns.<name>"]`
    `field_required` for a missing column, `fields["columns[<n>]"]` `field_invalid` for an unknown or repeated
    one (n from 0), `fields.rows` `field_required` (no rows) or `too_large {max: 1000}`. Blank lines are skipped.
    Otherwise 200 `ImportPreview {token|null, expires_at|null, counts: ImportCounts, rows: [ImportRow]}`:
    `ImportCounts {create, update, unchanged, error}`, `ImportRow {row, id|null, name, action:
    create|update|unchanged|error, fields}` (row: as a spreadsheet numbers it, the header is 1; fields: by column,
    the single create / update's field problems, e.g. `movement_steps[1]`, `name` `already_used`). A row with
    an `id` updates that exercise (an unknown or deleted id, or a second row for the same id, is `fields.id`
    `field_invalid`); one without creates a draft (its id from the slug, as `exercises.create`). Each row gets
    exactly the single create / update's checks (a published exercise must stay complete), and rows are checked
    against each other (two rows can't take one name or slug). `unchanged`: the row equals the exercise. Status,
    muscles and media are never imported. `token` is given only when no row has an error (fix the file and send
    it again otherwise); it can be applied for 15 minutes (`expires_at`), once, by the same staff member. A row
    shows at most 120 characters of its `id` and `name`. The preview doesn't wait for other exercise saves; if
    a row it changes is being saved by someone it waits at most 5 s, then 503 `unavailable` (send it again).
  - **Import, step 2: apply** `POST /v1/admin/exercises/import/{token}/apply` → 200 `ImportCounts` (error 0):
    every change of the preview in one transaction, with one audit row per created or edited exercise
    (`exercise.create` / `exercise.edit`, `details.via = "import"`) and one new catalogue version. If anything
    changed since the preview (an exercise edited by someone, a name taken meanwhile), or exercises were being
    saved by someone for more than 5 s → 409 `conflict` `details.reason` `import_outdated` and nothing is saved: send the file again for a new preview. An unknown,
    used, expired or someone else's token → 404.
- **Top bar** (built 2026-12-25; every staff role, `dashboard.view`):
  - `GET /v1/admin/search?q=` (`q` 2–80 characters, no NUL, else 422 `q`) → `[SearchHit {type:
    user|exercise|program|food|muscle, id, title, subtitle|null}]`: up to 5 per type, by title, only for the
    lists the caller's role may view (`users.view`, `exercises.view`, `programs.view`, `nutrition.view`,
    `muscles.view`), each matched by its list's own `q` (users: with an "@" the exact email, else part of the
    name). id: a user's uuid, else the catalogue id; title / subtitle: user = display name / email, exercise =
    name / category, program = name / workout category, food = name / category, muscle = name / common name.
    Shows nothing the list doesn't; finding a person writes no `user.view` audit row (opening their page does).
    Reports are not searched (their list has no text search).
  - `GET /v1/admin/notifications?limit=&cursor=` → `NotificationsPage {items: [AdminNotification], next_cursor,
    total, unread}` (keyset, newest first, the last 30 days): `AdminNotification {id, kind:
    report_new|video_ready|video_rejected, at, unread, target_id, name|null, detail|null}`. `report_new`: a
    report sent from the app (only for roles with `reports.view`; target_id = the report's id, detail = its
    type); `video_ready` / `video_rejected`: one of the caller's own exercise video uploads finished its check
    (target_id = the exercise id, name = its name, detail = the refusal reason code when rejected). Images are
    checked while they upload, so they have none. `unread` (on an item, and the count of every unread item): newer than the
    caller's last `POST /v1/admin/notifications/seen` (204; marks everything seen now). Nothing else is stored:
    the items are read from the reports and uploads themselves.
- A refused write that needs the admin's own sentence is 409 `conflict` with `details.reason`: `self` (your own
  account), `staff` (staff are never deleted), `no_primary_muscle`, `featured` (a live or scheduled slot shows
  it), `published_programs`, `in_use` (a program or a person's routine; for a food's logged servings also
  `details.portions`), `draft_exercise`, `builtin_group`, `group_not_empty`, `import_outdated` (an exercises CSV import changed
  since its preview), `suspended` / `no_password` (a password reset for a suspended account, or one that signs in
  with Google / Apple only), `overlap` / `undo_clash`
  (`details.clash` = the other entry's id, `details.featured` = that entry as `featured.list` shows it, with
  `item_name`).
  `details` also carries what blocks, as the admin's dialogs show it: `featured` = the blocking entry
  (`FeaturedItem`: `id, slot, item_id, start, end`), `programs` = `[{id, name}]` of the published programs
  (`published_programs`), `usage` = `exercises.usage` (an exercise's `in_use`).
- Field problems are 422 with the API's one path style (§2): `routines[0].exercises[1].sets`, `portions[0].grams`,
  `movement_steps[2]`, the same from the schema and from the service's own rules; a taken name, slug or
  routine id is `errors.already_used`. Free text is refused (422 `too_long`) above its column's length (program
  and routine name 80, routine focus 60, group name 40 on create and 60 on rename, food name 80,
  portion label 80, food source 600) and when it holds a NUL character (`field_invalid`).
- Program routine ids are global and never reused: no two routines share one, and a logged workout keeps its
  routine's id (`routine_ref`). A routine removed from a program is archived (hidden, its id stays taken). A new
  routine is sent with `id: null` and the server gives it the next free `{program_id}_r{n}`; a schedule day
  names its routine by `routine_id`, or by `routine_index` (its place in `routines`, 0-based) for a new one; an
  id the admin sends that another routine has or had is 422 `already_used`. A program is saved routine by
  routine (by id):
  what only the seed writes (target weights) stays; a food's portions likewise (by id). `estimated_minutes` in a routine is ignored (the server works it out).
- Deleting a catalogue item (exercise, program, food, muscle group) always archives it (`archived_at`): it
  leaves every list and public read, history keeps pointing at it, its key, slug and name are never given out
  again, and the seed never brings it back.
- Every successful write adds exactly one `audit_logs` row (bulk actions and an applied CSV import: one per
  changed exercise; an import preview and `notifications.seen` change no content and add none) and bumps `catalog_version` for catalogue changes;
  opening a user's page (`users.get`) adds a `user.view` row (who, whom, when; no personal data). Rows can't be
  changed or deleted (a database trigger). Audit rows name content and staff, never an app user
  (`target_name: null` for users and reports; `who_name: null` when the actor isn't staff or set no name).
  Reading them needs `audit.view` (admin, support; D-14 2026-12-11).
- `users.delete` takes `{typed_email}` (any case) and closes the account at once (sign-in ends, it leaves every
  list, its subscriptions leave `subscriptions.get` and its reports lose `reporter_name`); erasing its data is
  the deletion job (phase 10). Two admins suspending each other at once: one wins, the other gets 403.
- `lookups` also carries `people` (staff names by id; `name: null` until they set one, never their email),
  `today` (India date) and `uploadLimits` (`{image, video}`: the D-14 limits in force, `uploads` setting).
- `dashboard` (redesigned 2026-12-25): real counts over the last `days` India days, today included
  (`range: {days, start, end}`, `end` = today, `start` = end − (days − 1)). Shape:
  `{sample: false, range, kpis, attention, series, content, system: {database: "ok"}, recent}`.
  - `kpis`: exactly `users`, `exercises`, `programs`, in that order, each `{id, value, change_pct}`. `value` is
    the live total now: verified app users not deleted (staff left out), and exercises / catalogue programs not
    archived (drafts included). `change_pct` = (now − at the range start) / at the start × 100, 1 decimal,
    `null` when the start total is 0. "At the start" counts users verified before it and not deleted before it,
    and exercises / programs created before it and not archived before it (archiving is final and dated); a
    purged account has left the table and counts in neither.
  - `attention: {missing_media, drafts, open_reports}`: live exercises with no media file (no slot `ready`),
    draft exercises + draft programs, reports `open` or `in_review`.
  - `series`: `daily_active_users` (the people who saved a workout that India day; the server keeps no other
    per-day activity) and `workouts_per_day`, each `{id, total, change_pct, points: [{date, value}]}` with one
    point per day of the range. `total`: distinct people over the whole range / workouts in it; `change_pct`
    against the range of the same length just before it (`null` when that was 0).
  - `content: {exercises, programs, muscle_groups, foods, media_files}`: live counts; muscle groups built-in and
    custom, not archived; media files = the current file of each slot of a live exercise.
  - `system.database` is always `"ok"`: the counts were just read from it; a database that is down fails the
    request. There is no backup field (the server has no backup data to show).
- **Media uploads** (part 3) use the shared upload steps (ARCHITECTURE §11, §11a) and take no file name:
  `file_name` in `MediaFileVersion` is made by the server (`flat_bench_press_image_v2.webp`). Each route serves
  its own uploads only (the uploader's, of that screen). The worker writes the audit row (`media.upload`) when it
  keeps a file; refused files change no content. Media files stay in the private bucket; the public links
  (`Exercise.media.*.url`, `thumbnail_url`, the snapshot's `thumbnail`) stay null until the CDN
  (phase 11); the snapshot's `media` names the video through `GET /v1/exercises/{exercise_id}/video` (§6), while `media_status` already follows the slots (`ready` once a slot has a file, `failed` when an
  upload was refused and none has, else `pending`). Videos are checked by their own worker, one at a time, so a
  video upload may wait behind another; a check that runs out of time (a little under the worker's job
  timeout) ends `rejected` with `upload_failed`; one cut short by a worker restart stays `pending` and is run
  again after it.

Response shapes are the TypeScript types in `workoutiq-admin/src/shared/types/admin.ts` and `api/types.ts`
(`AdminExercise`, `MediaRow`, `ReportView`, `DashboardData`, …). A contract test compares the
FastAPI OpenAPI schemas with JSON fixtures generated from those types (BUILD_PLAN phase 9).
Note: `DashboardData.sample: true` and `SubscriptionsData.sample: true` are typed as literal `true` in the admin
today; the real API returns `false`, so the admin type changes to `boolean` (admin change, phase 9).

---

## 20. Response objects (short form)

```text
Me            {id, email, email_verified, has_password, role: user|admin|content_editor|support, plan: free|premium,
               status, profile: Profile, goals: Goals|null, settings: Settings, restored_at|null}
               (plan: from the subscriptions, API.md §15; goals is null until PUT /v1/me/goals; restored_at: §4.6
               item 11)
Profile       {full_name, date_of_birth, height_cm, gender: male|female|prefer_not_to_say|null,
               anatomical_model, units, active_program_id|null, avatar_url|null}   (avatar_url: a 5-minute link, owner only)
Goals         {goal, experience, activity_level|null, days_per_week, workout_minutes, equipment_preset, equipment_ids,
               diet_type|null, diet_modifiers}   (onboarding.json names and values)
ActiveProgram {program_id|null}
Settings      {theme, language, hr_to_account, activity_to_account, water_target_glasses, saved_muscles, meal_plans, saved_programs, program_days}
AppConfig     {coach_enabled, form_check_enabled, google_login, maintenance_message, min_app_version,
               grievance_contact: PublicGrievanceContact|null,
               limits: PublicLimits, plans: Plans, uploads: PublicUploads}   (GET /v1/meta/app-config; every
               setting the phone acts on is public; the daily caps, image sizes and client_names stay server-side)
PublicGrievanceContact {officer_name, email, privacy_notice_version}   (who answers privacy requests, for the
               phone's privacy screen; GrievanceContact without breach_contact_email)
PublicUploads {photo_max_mb, max_photos_total, new_photos}   (the photo limits the phone checks before starting
               an upload; new_photos is limits.daily.new_photos)
PublicLimits  {workout: WorkoutLimits}
WorkoutLimits {max_kg, max_reps, max_duration_s, max_exercises, max_sets_per_exercise}   (all integers; reps
               or seconds for a timed set; max_duration_s also bounds imports and activity sessions)
Limits        {workout: WorkoutLimits, daily: DailyLimits}
DailyLimits   {workouts, health_uploads, new_activity_sessions, new_meals, new_photos}   (per person in any 24 h)
ImageSizes    {photo_max_side, thumb_side, avatar_side, webp_quality}   (px, integers; the longest side the worker
               stores for new uploads; stored images keep their size; thumb_side < photo_max_side; webp_quality
               60–95, the stored WebP's quality)
Plans         {limits_enabled, free_routines, free_progress_ranges: [week|month|year]}   (what the free plan gets,
               DECISIONS D-19; limits_enabled: bool, default false = the other two and the premium mark on programs
               refuse nobody, D-24; free_progress_ranges: at least one, no repeats)
Uploads       {photo_max_mb, max_photos_total, image_max_mb, image_min_px, video_max_mb, video_max_s}   (integer MB: POST …/uploads with a larger `size` → 422 `size`
               `too_large {max}` in bytes; max_photos_total: progress photos kept per person; the image_/video_
               fields are the admin's upload limits, D-14: each can only be lowered below its ceiling, 5 MB / 600 px
               shorter side / 100 MB / 60 s)
ClientNames   {mobile, admin}   (what the "new sign-in" email calls each client)
AdminConfig   {values: ConfigValues, limits_ranges: {workout: {max_kg: Range, …}, daily: {workouts: Range, …},
               image_sizes: {photo_max_side: Range, thumb_side: Range, avatar_side: Range, webp_quality: Range},
               plans: {free_routines: Range}, uploads: {photo_max_mb: Range, max_photos_total: Range},
               coach: {daily_messages: Range, max_output_tokens: Range, monthly_budget_inr: Range,
               price_per_mtok_in_inr: Range, price_per_mtok_out_inr: Range},
               retention: {audit_log_months: Range, …every Retention field},
               own_items: {max_foods: Range, max_exercises: Range}},
               maintenance_message_max_chars, maintenance_message_forbidden_pattern, client_name_max_chars,
               client_name_pattern, min_app_version_pattern, sandbox_purchase_accounts_max}
               (GET /v1/admin/config and the PATCH answer; the rules are defined in the server's code.
               Read both patterns with `new RegExp(pattern, "u")`; client_name_pattern uses \p{…}, and a message
               matching maintenance_message_forbidden_pattern anywhere is refused; client names are trimmed first)
ConfigValues  {coach_enabled, form_check_enabled, maintenance_message, min_app_version, client_names: ClientNames,
               limits: Limits, image_sizes: ImageSizes, plans: Plans, uploads: Uploads, coach: CoachLimits,
               sandbox_purchase_accounts, retention: Retention, grievance_contact: GrievanceContact|null,
               own_items: OwnItems}
               (sandbox_purchase_accounts: user ids, lowercase with hyphens, at most sandbox_purchase_accounts_max
               (50), no repeats; default []; on the live server only these accounts get Premium from a store test
               purchase, §15)
CoachLimits   {daily_messages, fixed_replies_per_day, max_output_tokens, monthly_budget_inr, price_per_mtok_in_inr,
               price_per_mtok_out_inr}
               (integers, server-only, DECISIONS D-2: model answers per person per UTC day; fixed replies stored
               per person per UTC day (decision D; past it they stream unsaved); the longest answer in tokens; the monthly budget for everyone, in rupees; rupees per million input / output tokens,
               which price each answer for the budget — defaults are placeholders until set from the provider's
               price list)
Range         {min, max}
OwnItems      {max_foods, max_exercises}   (integers, server-only: own foods / exercises a person may keep, default
               200 / 100, ranges 10–1000 / 10–500; lowering it deletes nothing, only new ones past it are refused)
Retention     {audit_log_months, store_events_months, export_file_hours, export_row_days, staging_upload_hours,
               refresh_token_days, email_code_days}   (integers, server-only, DECISIONS D-9: how long the nightly
               purge keeps each kind of row; audit_log_months is at least 24, the database's own floor)
GrievanceContact {officer_name, email, privacy_notice_version, breach_contact_email}   (DECISIONS D-11; null
               until set, and once set it can be changed but not cleared (422 `fields.value` `field_required`);
               officer_name one line, 1–80 characters; privacy_notice_version like a consent version)
DataExport    {id, status: queued|building|ready|failed|expired, download_url|null, expires_at|null, created_at}
               (download_url: a 5-minute link, only while ready)
AccountDeletion {store_subscription: google_play|app_store|null}   (a store subscription that still renews; the
               person cancels it in that store)
Conversation  {id, title|null, created_at, updated_at}   (title: the first question's first 80 characters; null
               when it started with a self-harm message)
CoachMessage  {id, role: user|assistant, kind: model|self_harm|red_flag|safety|error, prompt_id|null, content, created_at}
               (a user message's kind is how it was answered; `model` = AI-written, labelled so in the app;
               `error` = the answer failed, content is what was sent before; a `self_harm` user message has
               empty content: the person's words are never stored, decision E)
CoachUsage    {today_messages, daily_limit}   (model answers today, UTC; fixed replies don't count)
NotificationPrefs {enabled, reminder_time, workout_reminders, scheduled_workouts, hydration_reminders,
               workout_completion, progress_reports, personal_records}   (the PUT body; JSON booleans only, never
               "true" or 1; reminder_time "HH:MM", 24-hour, the phone's local time; one switch per notifications.json
               type)
SavedNotificationPrefs NotificationPrefs + {saved}   (the GET and PUT answer; saved: false = never saved, these
               are the new-user defaults)
OwnExercise   {id, client_uuid, name, equipment_id, exercise_type: compound|isolation|stretching|cardio,
               unit: reps|time, primary_muscle_id, secondary_muscle_ids, own, deleted, updated_at}
               (id = `custom:<client_uuid>`; own: always true; §7a)
OwnFood       {id, client_uuid, name, per_100g: {kcal, protein_g, carbs_g, fat_g}, serving: {label, grams}|null, own,
               deleted, updated_at}   (id = `custom:<client_uuid>`; own: always true; §10a)
ConfigUpdate  {value}   (PATCH /v1/admin/config/{key} body: the key's whole value)
Workout       {id (server uuid), client_uuid, local_id, routine_id, name, started_at, duration_s, notes,
               exercises: [{exercise_id, sets: [Set], superset|null}], heart_rate: HeartRateSummary|null, received_at}
               (started_at keeps the offset the phone sent; +00:00 comes back as Z. heart_rate is the C6 summary
               of kind `workout` with this client_uuid, null when there is none)
SyncedSets    {workout_id, sets: [{client_uuid|null, id}]}   (C2 answer, in workout order: exercise, then set —
               the order the phone sends)
WorkoutSummary {id, client_uuid|null, source: app|imported, name, started_at, duration_s, exercise_count,
               set_count}   (set_count = done sets; an import's name is its type key, §4.5)
Set           {client_uuid|null, kg, reps|null, done, method, confidence, corrected, auto_reps}
HeartRateSummary {kind: workout|imported, ref, average_bpm, max_bpm, device}   (ref = the C6 path's id;
               the phone's HeartRateSummary model reads it)
ImportedWorkout {id, source_platform: health_connect|healthkit, source_record_id,
               type: strength_training|walking|other, started_at, duration_s, recorded_by, note,
               duplicate_choice: merge|keep_both|null, overlaps_workout_client_uuid, heart_rate|null}
               (id is the server's; heart_rate is the C6 summary of kind `imported` with ref
               `{source_platform}:{source_record_id}`. The
               phone's ImportedWorkout model names three of these differently — platform, id, choice — so it
               maps them rather than reading this with fromJson)
ActivitySyncResult {accepted, unchanged, deleted, rejected: [Rejected]}   (accepted = rows new or changed; unchanged =
               rows already stored the same or with nothing to delete, also a repeat within the body; deleted =
               rows removed by `value: null` days and `deleted_sessions`)
Rejected      {kind: day|session, index, code}   (index into the body's days or sessions; code `out_of_range` or
               `not_granted`)
ActivityTotals {steps, distance_m, active_energy_kcal, active_minutes, sleep_minutes, session_count,
               session_minutes}   (null = no data, never 0; sessions exclude those that are imported workouts)
DailySummary  ActivityTotals + {day, sources: [health_connect|healthkit]}
ActivityPeriod {first_day, last_day, days: [DailySummary], totals: ActivityTotals}
ActivitySession {id, source_platform: health_connect|healthkit, source_record_id,
               type: walking|running|cycling|other, started_at, duration_s, distance_m, active_energy_kcal,
               source_app}   (started_at keeps the offset the phone sent)
ConnectedHealthSource {id, platform: health_connect|healthkit, status: connected|disconnected, granted_types,
               last_sync_at}
ActivityGoal  {id, metric: steps|active_minutes, period: daily|weekly, target, active}
Muscle        {id (key), display_name, common_name, group, location, primary_function, secondary_function|null,
               related: [id], layer: superficial|deep, views}
AdminMuscle   Muscle + {updated_at}   (admin only, 2026-12-26: the row's last change, for "Last updated")
MuscleGroup   {id, display_name, group_word, order, icon|null, icon_label|null}   (icon: the group's glyph described
               for whoever draws it, not shown; icon_label: the glyph's screen-reader
               label. Both null on a group made in the admin)
Equipment     {id, display_name}
WorkoutCategory {id, name, description, level, days_per_week, equipment_note}
ExerciseCard  {id, name, category, difficulty: beginner|intermediate|advanced, exercise_type: compound|isolation|stretching|cardio,
               equipment_ids, primary_muscles, thumbnail_url (null until the CDN in phase 11),
               media_status: pending|ready|failed}   (ready: a slot has a file; failed: an upload was refused and
               none has)
Exercise      ExerciseCard + {slug, description, starting_position, movement_steps, breathing, common_mistakes, safety,
               recommended_sets, recommended_reps, recommended_rest, equipment_match, unlisted_equipment,
               muscles: [{id, role}], media: {image: {status, url}, video: {status, url}}, similar: [id]}
               (similar = up to 6 exercises of the same kind — strength, stretching or cardio — sharing the
               most primary muscles)
CatalogSnapshot {catalog_version, lang: en, muscles: [Muscle], muscle_groups: [MuscleGroup],
               exercises: [CatalogExercise], exercise_muscles: [CatalogMapping], equipment: [Equipment],
               workout_categories: [WorkoutCategory]}   (GET /v1/catalog: the seed files' shapes, §6)
CatalogExercise {id, name, slug, category, description, difficulty: beginner|intermediate|advanced,
               exercise_type: compound|isolation|stretching|cardio, equipment_ids, equipment_match: all|any, unlisted_equipment|null,
               starting_position, movement_steps, breathing, common_mistakes, safety, recommended_sets,
               recommended_reps, recommended_rest, thumbnail|null, media|null, media_status: pending|ready|failed}
               (one row of exercises.json; thumbnail null; media = "/api/v1/exercises/{id}/video?v={version}"
               when the video slot is ready, else null)
CatalogMapping {exercise_id, muscle_id, role: primary|secondary}   (one row of exercise_muscles.json)
ProgramCard   {id, name, category_id, level, weeks|null, days_per_week, access: free|premium, description}
               (catalogue programs always have category_id, level, days_per_week and description)
Program       {id, name, category_id, level, weeks, days_per_week, access: free|premium, description, schedule,
               routines}
               schedule = [{day: mon…sun, routine_id|null}]; routines = [{id, name, focus, estimated_minutes,
               exercises: [{exercise_id, sets, reps, rest_s, notes}]}]
Food          {id, display_name, diet_tags, category, state, per_100g, portions, estimate, source,
               note|null, flag|null}
               per_100g = {kcal, protein_g, carbs_g, fat_g}; portions = [{id, label, grams, approx, basis, flag|null}]
MealPlan      {id, name, diet_type, modifiers, sample, meals: {breakfast|lunch|snack|dinner: [{food_id,
               portion_id, quantity}]}}
CustomRoutine {id (the phone's client_id), name, focus, estimated_minutes, days: [mon…sun], source_routine_id|null,
               created_at, updated_at, exercises: [CustomRoutineExercise]}   (created_at in the offset the phone sent;
               updated_at here and in Meal, WaterDay and BodyMeasurement: the server's UTC time of the last write,
               new on every write that stores something, also one that changes no value)
CustomRoutineExercise {exercise_id, sets, reps (text such as 8-12), rest_s, notes|null, kg|null, superset|null}
Meal          {client_id, eaten_on, meal, food_id, portion_id, quantity, grams, kcal, protein_g, carbs_g, fat_g,
               logged_at|null, updated_at}   (schema `LoggedMeal`; amounts to 0.01, estimates)
MealList      {items: [Meal], day_totals: [DayTotals], estimate}
DayTotals     {day, kcal, protein_g, carbs_g, fat_g}   (sums of the stored amounts; the apps round for display)
WaterDay      {day, glass_ml, glasses, water_ml, updated_at}
NutritionSummary {day, kcal, protein_g, carbs_g, fat_g, water_ml, estimate}
BodyMeasurement {id, measured_on, weight_kg|null, chest_cm|null, waist_cm|null, arm_cm|null, thigh_cm|null, hip_cm|null,
               updated_at}
ProgressPhoto {id, client_uuid, taken_on, thumb_url, url}   (client_uuid: the phone's id, the one to delete by;
               5-minute links, owner only; WebP)
Upload        {id, status: awaiting_upload|pending|ready|rejected|expired, upload_url|null, upload_headers|null,
               expires_at|null, reason|null, result|null}
               (expires_at null only in the answer to starting a photo that is already kept.
               upload_url and upload_headers only when a start answers `awaiting_upload`: PUT the file there with exactly those headers —
               Content-Type and Content-Length are signed. reason: `file_type_not_allowed`, `file_too_large`,
               `file_unreadable`, `file_has_hidden_content` when rejected; admin uploads also `image_too_small`,
               `video_too_long`. result when ready: `{"photo_id": …}` for a progress photo,
               `{exercise_id, kind, version}` for exercise media)
MediaRow      {exercise_id, name, exercise_status: draft|published, media: {image: AdminMediaSlot, video: AdminMediaSlot}}
AdminMediaSlot {status: pending|ready|failed, current: MediaFileVersion|null, history: [MediaFileVersion]}
               (the admin's `MediaSlot`; history newest first)
MediaFileVersion {version, file_name, size_mb, uploaded, by|null}
Progress      {range: week|month|year, first_day, last_day, estimate, weeks: [WeekStats], consistency: Consistency,
               weight_trend: WeightTrend, strength: [StrengthSeries]|null, prs: [PersonalRecord]}
               (strength only with ?strength=true; prs = current records set within the range)
WeekStats     {week_start, current, workouts, sets, volume_kg, minutes}   (local Monday weeks from the first
               workout on; current = the week of last_day, not finished. workouts, sets (every done set) and
               minutes count every exercise; volume_kg only strength exercises: not stretching or cardio)
Consistency   {consistent_weeks, finished_weeks}   (of the last 8 finished weeks in range)
WeightTrend   {entries: [WeightPoint], change_kg|null, change_since|null}   (change: the latest weight minus the
               latest entry ≥ 28 days before it)
WeightPoint   {measured_on, weight_kg}
StrengthSeries {exercise_id, e1rm_series: [E1rmPoint]}
E1rmPoint     {day, e1rm}   (Epley, an estimate; the best of each workout)
PersonalRecord {exercise_id, record_type: heaviest_set|best_e1rm|most_reps_bodyweight, value, kg, reps,
               workout_set_id, achieved_at}   (achieved_at: the workout's start, in its local offset; strength exercises only)
Recovery      {estimate, as_of, muscles: [MuscleRecovery], suggestions: [group_id]}
MuscleRecovery {muscle_id, status: no_data|ready|recovering|fatigued, last_trained_at|null, hours_since|null, load_72h}
Subscription  {plan: free|premium, status: active|in_grace|on_hold|cancelled|expired|refunded|revoked|null,
               store: google_play|app_store|null, product_key|null, started_at|null, renews_on|null,
               access_until|null}
               (the subscription giving access, else the latest; started_at, renews_on and access_until are UTC
               instants: started_at is the first purchase, renews_on and access_until are set only while it gives
               access, renews_on only when it renews by itself; all null on the free plan with no subscription)
SubscriptionPlan {id: premium, products: [StoreProduct]}
StoreProduct  {key, period: month|year, play_product_id|null, app_store_product_id|null}
ExercisesSummary {total, published, draft, media_pending}   (admin list summaries, §19; integers)
ProgramsSummary {total, published, draft, premium}
FoodsSummary  {total, veg, vegan, egg, non_veg}
UsersSummary  {total, active_7d, premium, suspended}
ReportsSummary {open, assigned_to_me, resolved_7d}
BulkRequest   {action: publish|unpublish|delete, ids: [exercise id]}   (1–100, each once)
BulkResult    {results: [BulkOutcome]}
BulkOutcome   {id, result: done|blocked, error: ErrorBody|null}   (ErrorBody: ARCHITECTURE §12, request_id null)
ImportPreview {token|null, expires_at|null, counts: ImportCounts, rows: [ImportRow]}
ImportCounts  {create, update, unchanged, error}
ImportRow     {row, id|null, name, action: create|update|unchanged|error, fields: {path: {key, params}}}
SearchHit     {type: user|exercise|program|food|muscle, id, title, subtitle|null}
NotificationsPage {items: [AdminNotification], next_cursor|null, total, unread}
AdminNotification {id, kind: report_new|video_ready|video_rejected, at, unread, target_id, name|null, detail|null}
```
