# workoutIQ backend: data model

Status: **§1 and the `audit_logs` / `app_config` tables of §14 are built (phase 1, migration `0001`); the rest is
plan.** PostgreSQL 16. Every change goes through an Alembic migration. Date: 2026-12-10.

Spec §22 lists 31 tables; all 31 are here under the same names (marked **§22**). Tables the other sources need are
marked with their source. Table and column names here are the ones used in [API.md](API.md) and
[BUILD_PLAN.md](BUILD_PLAN.md).

---

## 0. Conventions (apply to every table unless the table says otherwise)

| Rule | Detail |
|---|---|
| Primary key | `id uuid PRIMARY KEY DEFAULT gen_random_uuid()` (spec §22 "UUID identifiers") |
| Timestamps | `created_at timestamptz NOT NULL DEFAULT now()`, `updated_at timestamptz NOT NULL DEFAULT now()` (set on update by the ORM). Shown below only when a table differs. |
| Foreign keys | Always declared. `ON DELETE CASCADE` from a user to their private rows; `RESTRICT` from personal data to catalogue rows (an exercise in someone's history can't be hard-deleted, see §15). |
| Enums | `text` + `CHECK (col IN (…))`, not Postgres enum types: adding a value is a one-line migration. |
| Catalogue ids | Catalogue rows have a UUID `id` **and** a `key text UNIQUE NOT NULL CHECK (key ~ '^[a-z0-9_]+$')` holding the id from `fitzone-design/data` (`flat_bench_press`, `pectoralis_major_clavicular`). The API shows `key` as the public `id`, because the phone, the admin and the 3D mesh names all use these ids today (AGENTS.md "Muscle IDs … One ID per structure, everywhere"). Foreign keys use the UUID. **Confirm: D-17.** |
| Translations | Catalogue rows have `i18n jsonb NOT NULL DEFAULT '{}'` shaped `{"hi": {"name": "…", "description": "…"}}` from `data/i18n/hi_IN/*.json`. |
| Owner | Private rows have `user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE` and an index starting with `user_id`. |
| Extensions | `pgcrypto` (gen_random_uuid), `citext` (emails), `pg_trgm` (search), `btree_gist` (no-overlap featured dates). |
| Naming | SQLAlchemy naming convention so constraint names are stable in migrations: `pk_%(table)s`, `fk_%(table)s_%(col)s_%(referred)s`, `uq_%(table)s_%(cols)s` (every column of the constraint, `column_0_N_name`), `ix_…`, `ck_…`. |
| Times | Stored in UTC (`timestamptz`). Where the phone sent a local offset that the export must give back (`started_at` "+05:30"), the offset is kept in `tz_offset_min smallint`. |

Type shorthand below: `uuid`, `text(n)` = text with `CHECK (char_length(col) <= n)`, `num(p,s)` = numeric(p,s),
`ts` = timestamptz, `int2/int4` = smallint/integer, `[]` = Postgres array.

---

## 1. Auth, users, profile

### `users` §22
| Column | Type | Notes |
|---|---|---|
| email | citext UNIQUE NOT NULL | lower-cased; checked by `email-validator` |
| email_verified_at | ts NULL | |
| password_hash | text NULL | Argon2id. NULL until the email is verified (set on the code screen, ARCHITECTURE §6.1) and for Google/Apple-only accounts. An unverified user has no `profiles`, `user_settings` or `user_consents` rows yet; verify-email writes them |
| status | text NOT NULL DEFAULT 'active' | CHECK in (`active`, `suspended`, `deleted`) |
| last_active_at | ts NULL | updated at most once per hour per user (cheap) |
| deleted_at | ts NULL | set when deletion is requested; the row is then purged (§16) |

Indexes: unique(email). (status) and (last_active_at) come with the admin user list (phase 9), the first query
that filters on them.

### `user_roles` §22
Staff roles only (everyone is a `user` without a row).
| Column | Type | Notes |
|---|---|---|
| user_id | uuid UNIQUE FK users CASCADE | one staff role per person (admin_demo.json) |
| role | text NOT NULL | CHECK in (`admin`, `content_editor`, `support`) |
| granted_by | uuid NULL FK users SET NULL | indexed (FK; a deleted granter sets NULL) |

### `auth_identities` (Google / Apple sign-in; pending.md #13)
| user_id | uuid FK | |
|---|---|---|
| provider | text | CHECK in (`google`, `apple`) |
| subject | text(255) | the provider's stable user id (`sub`) |
UNIQUE (provider, subject); index (user_id).

### `refresh_tokens` (spec §27 rotation; one row per issued refresh token)
| Column | Type | Notes |
|---|---|---|
| user_id | uuid FK CASCADE | |
| family_id | uuid NOT NULL | all rotations of one sign-in (the `fam` claim) |
| jti_hash | bytea UNIQUE NOT NULL | SHA-256 of the token id; the token itself is never stored |
| client | text | CHECK in (`mobile`, `admin`) |
| expires_at | ts NOT NULL | |
| used_at | ts NULL | first rotation; the token is still accepted for 15 s after it (parallel refreshes, ARCHITECTURE §6.2) |
| revoked_at | ts NULL | |
Indexes: (user_id); (family_id). (expires_at) comes with the nightly purge job. No `updated_at`.

### `email_codes` (the OTP codes; rules in ARCHITECTURE §6.1 "OTP codes")
| Column | Type | Notes |
|---|---|---|
| user_id | uuid FK CASCADE | |
| purpose | text | CHECK in (`verify_email`, `reset_password`) |
| code_hmac | bytea | HMAC-SHA256(`OTP_PEPPER`, `purpose:user_id:code`); the code itself is never stored |
| expires_at | ts | 10 min after sending |
| attempts | int2 DEFAULT 0 | max 5; claimed before each compare, then the code is dead |
| used_at | ts NULL | set when used, and when a newer code for the same user + purpose is sent |
| created_at | ts | no `updated_at` |
Index (user_id, purpose, created_at): verify reads the newest code.

### `profiles` §22 (1 : 1 with users; `user_id` is the primary key)
| Column | Type | Notes |
|---|---|---|
| user_id | uuid PK FK CASCADE | |
| full_name | text(80) NULL | onboarding `full_name` |
| date_of_birth | date NULL | 18+ check at register |
| height_cm | num(4,1) NULL | CHECK 50–272 |
| sex_for_formulas | text NULL | CHECK in (`male`, `female`); optional, formulas only (PLAN.md decision 9) |
| anatomical_model | text NOT NULL DEFAULT 'male' | CHECK in (`male`, `female`) |
| units | text NOT NULL DEFAULT 'kg' | CHECK in (`kg`, `lb`) (onboarding.json weight units) |
| avatar_object_key | text NULL | private bucket |
| active_plan_id | uuid NULL FK workout_plans SET NULL | export `active_program_id`. Added with `workout_plans` (phase 2/5), not in `0001` |

### `user_goals` §22 (1 : 1; `user_id` PK) — the onboarding answers
| goal | text | onboarding `goal` values |
|---|---|---|
| experience | text | CHECK in (`beginner`, `intermediate`, `advanced`) |
| activity_level | text NULL | |
| days_per_week | int2 | CHECK 1–7 |
| workout_minutes | int2 | CHECK 10–240 |
| equipment_preset | text | |
| equipment_keys | text[] | equipment keys; checked against `equipment.key` by the service |
| diet_type | text | CHECK in (`vegetarian`, `non_vegetarian`, `vegan`) (three options, pending.md decision 8) |
| diet_modifiers | text[] | e.g. `high_protein`, `budget` |

### `user_settings` (1 : 1; `user_id` PK) — export group "other settings"
| theme | text DEFAULT 'dark' | CHECK in (`dark`, `light`, `system`) |
|---|---|---|
| language | text DEFAULT 'en' | CHECK in (`en`, `hi`) |
| hr_to_account | bool NOT NULL DEFAULT false | "Save heart rate to your account" (sync_privacy.json `hr_sync.default` false) |
| hr_to_account_changed_at | ts NULL | |

### `user_consents` (DPDP notice)
| kind | text | CHECK in (`terms`, `privacy_notice`) |
|---|---|---|
| version | text(20) | version of the text accepted |
| accepted_at | ts | |
| withdrawn_at | ts NULL | |
Index (user_id, kind).

---

## 2. Catalogue (muscles, groups, equipment, exercises, mappings, media, anatomy)

### `muscle_groups` §22 — seed `muscle_groups.json`
| key | text UNIQUE | `chest`, `back`, … |
|---|---|---|
| display_name | text(60) UNIQUE | admin rename keeps it unique |
| group_word | text(40) | |
| sort_order | int2 | `order` in JSON |
| custom | bool DEFAULT false | created in the admin (only these can be deleted, and only when empty) |
| i18n | jsonb | |

### `anatomical_muscles` §22 — seed `muscles.json`
| key | text UNIQUE | spec §6 id = 3D mesh base name |
|---|---|---|
| display_name, common_name | text(120) | |
| group_id | uuid FK muscle_groups RESTRICT | |
| location, primary_function, secondary_function | text(600) | |
| layer | text | CHECK in (`superficial`, `deep`) |
| views | text[] | subset of (`front`, `back`, `left`, `right`) |
| i18n | jsonb | |
No delete endpoint: muscles are never deleted (admin `types.ts` muscles.deleteGroup note). Index (group_id).

### `muscle_related` — `muscles.json related`
PK (muscle_id, related_muscle_id), both FK anatomical_muscles CASCADE; CHECK (muscle_id <> related_muscle_id).
No id/timestamps.

### `equipment` §22 — seed `equipment.json`
`key`, `display_name text(60)`, `i18n`.

### `workout_categories` (spec §12; seed `workout_categories.json`)
`key`, `name text(60)`, `description text(300)`, `level text`, `days_per_week int2`, `equipment_note text(200)`, `i18n`.

### `exercises` §22 — seed `exercises.json`
| Column | Type | Notes |
|---|---|---|
| key | text UNIQUE | `flat_bench_press` |
| slug | text UNIQUE | `flat-bench-press` |
| name | text(80) | |
| category | text | one of the exercise categories (`chest`, `back`, … ) |
| description | text(600) | |
| difficulty | text | CHECK in (`beginner`, `intermediate`, `advanced`) |
| exercise_type | text | CHECK in (`compound`, `isolation`) |
| equipment_match | text | CHECK in (`all`, `any`) |
| unlisted_equipment | text(120) NULL | |
| starting_position, breathing | text(600) | |
| movement_steps, common_mistakes, safety | text[] | |
| recommended_sets, recommended_reps, recommended_rest | text(40) | as written ("3–4", "8–12") |
| status | text DEFAULT 'draft' | CHECK in (`draft`, `published`); seed rows are `published` |
| updated_by | uuid NULL FK users SET NULL | admin "updated by"; NULL = untouched seed row |
| archived_at | ts NULL | soft delete (§15) |
| i18n | jsonb | |
Indexes: GIN `name gin_trgm_ops`; (status, category); (difficulty).

### `exercise_equipment` §22 — `exercises.json equipment_ids`
PK (exercise_id, equipment_id); FKs CASCADE / RESTRICT. Index (equipment_id).

### `exercise_muscles` §22 — seed `exercise_muscles.json` (spec §10)
| exercise_id | uuid FK exercises CASCADE | |
|---|---|---|
| muscle_id | uuid FK anatomical_muscles RESTRICT | |
| role | text | CHECK in (`primary`, `secondary`) |
| contribution | num(3,2) NULL | spec §10 "where supported by validated content"; no data has it yet, so NULL |
PK (exercise_id, muscle_id). Index (muscle_id, role) for "exercises for this muscle". Publish rule: ≥1 primary
(admin `exercises.publish`).

### `exercise_media` §22 — one row per exercise per kind (the admin's media "slot")
| exercise_id | uuid FK CASCADE | |
|---|---|---|
| kind | text | CHECK in (`image`, `video`) |
| status | text DEFAULT 'pending' | CHECK in (`pending`, `ready`, `failed`) — "Demo video, pending" until a real file exists (CLAUDE.md "no invented exercise media") |
| current_file_id | uuid NULL FK media_files SET NULL | |
UNIQUE (exercise_id, kind).

### `media_files` — every uploaded version of a slot or model (admin `MediaFileVersion`)
| exercise_media_id | uuid NULL FK CASCADE | |
|---|---|---|
| anatomy_model_id | uuid NULL FK CASCADE | |
| version | int4 | per slot, never reused |
| bucket, object_key | text | |
| file_name | text(200) | as uploaded (shown in the admin) |
| content_type | text | checked from bytes |
| size_bytes | int8 | |
| width_px, height_px | int4 NULL | images |
| duration_s | num(6,2) NULL | video |
| sha256 | bytea | |
| uploaded_by | uuid NULL FK users SET NULL | |
CHECK exactly one of (exercise_media_id, anatomy_model_id) is set. UNIQUE (exercise_media_id, version).

### `media_uploads` — staging for every upload (admin media, GLB, progress and profile photos)
| user_id | uuid FK CASCADE | the uploader |
|---|---|---|
| purpose | text | CHECK in (`exercise_image`, `exercise_video`, `anatomy_glb`, `progress_photo`, `profile_photo`) |
| target_ref | jsonb | e.g. `{"exercise": "face_pull", "kind": "video"}` / `{"body": "male"}` |
| declared_name, declared_type | text | |
| declared_size | int8 | |
| staging_key | text | `staging/{uuid}` in the private bucket |
| status | text | CHECK in (`awaiting_upload`, `checking`, `ready`, `failed`, `expired`) |
| failure_key | text NULL | copy key (`media.too_long`, …) |
| result | jsonb NULL | checks done (type, size, pixels, length, mesh names, duplicates) |
| expires_at | ts | 1 h for `awaiting_upload` |
Index (status, expires_at).

### `anatomy_bodies` — version counter per body (so a number is never reused, admin `ModelState.last_version`)
`body text PRIMARY KEY CHECK (body IN ('male','female'))`, `last_version int4 NOT NULL`. No uuid (two rows).

### `anatomy_models` §22 — one row per model version — seed `anatomy_manifest.json models`
| Column | Type | Notes |
|---|---|---|
| key | text UNIQUE | `male_placeholder_v1` |
| body | text FK anatomy_bodies | |
| version | int4 | |
| status | text | CHECK in (`current`, `draft`, `previous`, `rolled_back`) |
| placeholder | bool | the seed mannequin is `true` (labelled everywhere) |
| display_name | text(120) | |
| format, format_note | text | |
| glb_file_id | uuid NULL FK media_files | NULL for the procedural placeholder |
| generated_at, generator | ts, text | manifest provenance |
| published_at | ts NULL | |
| uploaded_by | uuid NULL FK users SET NULL | |
UNIQUE (body, version). Partial UNIQUE (body) WHERE status='current'. Partial UNIQUE (body) WHERE status='draft'.

### `anatomy_meshes` §22 — the manifest: mesh names in one model version
| model_id | uuid FK anatomy_models CASCADE | |
|---|---|---|
| mesh_name | text(120) | from the file's objects, never typed (admin rule) |
| side | text NULL | CHECK in (`left`, `right`) |
| layer | text NULL | |
| category | text NULL | |
UNIQUE (model_id, mesh_name).

### `anatomy_model_structures` §22 — mesh → muscle mapping per version
| model_id | uuid FK CASCADE | |
|---|---|---|
| mesh_id | uuid UNIQUE FK anatomy_meshes CASCADE | each mesh used once |
| muscle_id | uuid FK anatomical_muscles RESTRICT | |
Index (model_id, muscle_id).

### `anatomy_no_mesh_decisions` — "No mesh in this model" / "Publish without {mesh}" (admin `NoMeshDecision`)
PK (model_id, muscle_id); `mesh_names text[]`, `partial bool`, `decided_by uuid NULL`, `decided_at ts`.

---

## 3. Programs and routines

Spec §22 has `workout_plans` and `workout_plan_exercises`. The data (`programs.json`) nests program → routines →
exercises plus a weekly schedule, and the phone's custom routines are a single routine with a weekday. So two
helper tables are added.

### `workout_plans` §22
| Column | Type | Notes |
|---|---|---|
| kind | text | CHECK in (`program`, `custom_routine`) |
| key | text NULL UNIQUE | catalogue programs: `full_body_3day` |
| owner_user_id | uuid NULL FK users CASCADE | custom routines only |
| client_id | text(64) NULL | the phone's id for a custom routine (`custom_my_arm_day`) |
| name | text(80) | |
| category_id | uuid NULL FK workout_categories | |
| level | text NULL | |
| weeks | int2 NULL | |
| days_per_week | int2 NULL | |
| access | text DEFAULT 'free' | CHECK in (`free`, `premium`) (spec §26) |
| description | text(600) NULL | |
| status | text DEFAULT 'draft' | programs: draft/published; custom routines: always `published` |
| archived_at | ts NULL | |
| i18n | jsonb | |
CHECKs: `kind='program'` ⇒ `owner_user_id IS NULL AND key IS NOT NULL`; `kind='custom_routine'` ⇒
`owner_user_id IS NOT NULL AND client_id IS NOT NULL`. Partial UNIQUE (owner_user_id, client_id). Index (kind, status).

### `workout_plan_routines` (+) — a routine inside a plan
| plan_id | uuid FK workout_plans CASCADE | |
|---|---|---|
| key | text NULL | program routines: `fb_a`, `ul_upper_a` (workouts point at these); partial UNIQUE (key) |
| name | text(80) | |
| focus | text(60) | |
| estimated_minutes | int2 | |
| position | int2 | UNIQUE (plan_id, position) |
| i18n | jsonb | |

### `workout_plan_exercises` §22
| routine_id | uuid FK workout_plan_routines CASCADE | |
|---|---|---|
| exercise_id | uuid FK exercises RESTRICT | blocks deleting an exercise a program/routine uses (PLAN.md v0.9 "Locked deletes") |
| position | int2 | UNIQUE (routine_id, position) |
| sets | int2 | CHECK 1–20 |
| reps | text(20) | target as written, "5–8", "20–45 s" |
| rest_s | int2 | CHECK 0–900 |
| notes | text(200) NULL | |
| target_kg | num(6,2) NULL | custom routines carry a kg |
Index (exercise_id) for usage checks.

### `workout_plan_schedule` (+) — the week
PK (plan_id, weekday); `weekday text CHECK in (mon…sun)`; `routine_id uuid NULL FK workout_plan_routines CASCADE`
(NULL = rest day).

### `favorite_exercises` §22
PK (user_id, exercise_id); `created_at`. Export key `favourites`.

---

## 4. Workouts and sets (the Flutter sync contract)

### `user_workouts` §22 — one finished workout from the phone
| Column | Type | Notes |
|---|---|---|
| user_id | uuid FK CASCADE | |
| client_uuid | uuid NOT NULL | the phone's id = Idempotency-Key |
| local_id | text(64) NULL | the phone's own `id` (export field `workouts[].id`) |
| routine_ref | text(64) NULL | `routine_id` from the phone: a program routine key or a custom routine `client_id`. Not a FK: a custom routine may exist only on the phone |
| name | text(80) | |
| started_at | ts NOT NULL | |
| tz_offset_min | int2 NOT NULL | the offset the phone sent, for the export round-trip |
| duration_s | int4 NOT NULL | CHECK 1–86 400 (so "end after start", gym guide §10) |
| ended_at | ts GENERATED ALWAYS AS (started_at + duration_s * interval '1 second') STORED | |
| notes | text(2000) NULL | |
| received_at | ts NOT NULL DEFAULT now() | last time the phone sent it |
UNIQUE (user_id, client_uuid). Index (user_id, started_at DESC, id DESC) for history pages.
Merged-import link: kept on the import row (`imported_workouts.overlaps_workout_id` + `duplicate_choice='merge'`);
export builds `merged_import_id` from it.

### `workout_exercises` §22
| user_workout_id | uuid FK user_workouts CASCADE | |
|---|---|---|
| exercise_id | uuid FK exercises RESTRICT | resolved from the payload's `exercise_id` key; unknown key → 422 |
| position | int2 | order in the payload; UNIQUE (user_workout_id, position) |

### `workout_sets` §22 — the per-set record (PLAN.md milestone 1, gym guide §8)
| Column | Type | Notes |
|---|---|---|
| user_workout_id | uuid FK CASCADE | for the per-workout unique |
| workout_exercise_id | uuid FK workout_exercises CASCADE | |
| client_uuid | uuid NOT NULL | UNIQUE (user_workout_id, client_uuid) |
| position | int2 | set number in the exercise, 1-based |
| kg | num(6,2) NOT NULL | CHECK 0–1000. Per dumbbell; bodyweight = 0 (demo.json conventions) |
| reps | int4 NULL | CHECK 0–3600. Seconds for timed exercises ("20–45 s"), so the upper bound is an hour |
| done | bool NOT NULL | CHECK (done OR reps IS NULL) — a skipped set has no reps |
| method | text NOT NULL DEFAULT 'manual' | CHECK in (`manual`, `camera`, `imu`, `watch`, `fused`) |
| confidence | num(4,3) NULL | CHECK 0–1 |
| corrected | bool NOT NULL DEFAULT false | |
| auto_reps | int4 NULL | CHECK 0–3600. The count before the person's correction; deletable on its own (`DELETE /v1/me/auto-reps`) |
Index (workout_exercise_id, position). No raw camera or motion data, ever (gym guide §10, §12).

### `heart_rate_summaries` (+) — `PUT /v1/heart-rate/{kind}/{id}`; only while `hr_to_account` is on
| Column | Type | Notes |
|---|---|---|
| user_id | uuid FK CASCADE | |
| subject_kind | text | CHECK in (`workout`, `imported`) — the contract's `{kind}` |
| subject_ref | text(255) | `{id}`: the workout's client_uuid, or the health app's record id |
| user_workout_id | uuid NULL FK user_workouts CASCADE | filled when the workout is on the server |
| imported_workout_id | uuid NULL FK imported_workouts CASCADE | filled when the import is on the server |
| average_bpm | int2 | CHECK 25–250 |
| max_bpm | int2 | CHECK 25–250 AND max_bpm >= average_bpm |
| device_name | text(64) NULL | the name as shown, never the address (wearables.json) |
UNIQUE (user_id, subject_kind, subject_ref). Stored by reference so the phone can send a summary before or after the
workout itself (the sync pass sends workouts, then deletions, then heart rate).

### `workout_history` §22 — a **view**, not a table
`CREATE VIEW workout_history AS` the user's `user_workouts` UNION the `imported_workouts` that are shown in History
(choice `keep_both`, or no overlap), with a `source` column (`app` / `imported`). One copy of each workout, one
place to page through history.

### `progress_records` §22 — personal records (progress.json `strength.personal_records`)
| user_id | uuid FK CASCADE | |
|---|---|---|
| exercise_id | uuid FK exercises RESTRICT | |
| record_type | text | CHECK in (`heaviest_set`, `best_e1rm`, `most_reps_bodyweight`) |
| value | num(7,2) | kg, e1RM (estimate, Epley) or reps |
| kg, reps | num(6,2), int4 | the set that made it |
| workout_set_id | uuid FK workout_sets CASCADE | |
| achieved_at | ts | |
UNIQUE (user_id, exercise_id, record_type). Rebuilt by the `refresh_progress_records` job after each workout
change (derived data; never typed in).

---

## 5. Imported workouts and duplicates (wearables.json, PLAN.md milestone 4)

### `imported_workouts` (+)
| Column | Type | Notes |
|---|---|---|
| user_id | uuid FK CASCADE | |
| source_platform | text | CHECK in (`health_connect`, `healthkit`) |
| source_record_id | text(255) | the health app's record id |
| type | text | CHECK in (`strength_training`, `walking`, `other`) (wearables.json `workout_types`) |
| started_at | ts, `tz_offset_min` int2 | |
| duration_s | int4 | CHECK 1–86 400 |
| recorded_by | text(120) NULL | "Recorded by: …" app name |
| note | text(500) NULL | the person's own note |
| duplicate_choice | text NULL | CHECK in (`merge`, `keep_both`); NULL = not chosen (held out of History) |
| overlaps_workout_id | uuid NULL FK user_workouts SET NULL | the logged workout it overlaps (≥50 % of the shorter one, wearables.json `duplicate_rule`) |
UNIQUE (user_id, source_platform, source_record_id). Index (user_id, started_at DESC).
Imports have no sets: they never change strength progress, PRs or recovery (`wearables.dart` ImportedWorkout doc).

---

## 6. Devices and connections

### `connected_health_sources` (activity spec §6)
| user_id | uuid FK CASCADE | |
|---|---|---|
| platform | text | CHECK in (`health_connect`, `healthkit`) |
| status | text | CHECK in (`connected`, `disconnected`) |
| granted_types | text[] | e.g. `workouts_read`, `heart_rate_read`, later `steps_read` … (names from wearables.json `data_types`) |
| last_sync_at | ts NULL | |
UNIQUE (user_id, platform). Note: today sync_privacy.json keeps "device connections" **on the phone only**. This
table is written only when the person turns on server sync for activity (phase 4b) — see D-8.

### `push_devices` (spec §25, only if D-3 picks server push)
| user_id | uuid FK CASCADE | |
|---|---|---|
| platform | text | CHECK in (`android`, `ios`) |
| token | text UNIQUE | FCM/APNs token |
| app_version, locale | text | |
| last_seen_at | ts | |
Bluetooth heart-rate devices are **not** stored on the server (wearables.dart `PairedDevice`: "kept on this phone
only").

---

## 7. Activity (activity spec §6, exact table names)

### `activity_records`
| Column | Type | Notes |
|---|---|---|
| user_id | uuid FK CASCADE | |
| source_platform | text | CHECK in (`health_connect`, `healthkit`) |
| source_record_id | text(255) | dedupe key part |
| activity_type | text NULL | e.g. `walking` |
| metric_type | text | CHECK in (`steps`, `distance`, `active_energy`, `exercise_duration`, `heart_rate`, `resting_heart_rate`, `sleep_duration`) |
| value | num(12,3) | never NULL: "no data" is a missing row, not a zero (activity spec §3) |
| unit | text | CHECK per metric: steps `count`, distance `m`, energy `kcal`, durations `s`, heart rate `bpm` (conversion documented, activity spec §6) |
| start_time, end_time | ts | CHECK end_time >= start_time |
| source_device | text(120) NULL | the device/app name as the platform gives it |
| imported_at | ts | |
UNIQUE (user_id, source_platform, source_record_id, metric_type). Index (user_id, metric_type, start_time).
Granularity (raw records vs daily totals only) is **D-8**.

### `activity_sessions`
| user_id | uuid FK | |
|---|---|---|
| source_platform, source_record_id | text | UNIQUE (user_id, source_platform, source_record_id) |
| session_type | text | CHECK in (`walking`, `running`, `cycling`, `other`) |
| start_time, end_time | ts | |
| duration_s | int4 | |
| distance_m, active_energy_kcal, avg_hr_bpm | numeric NULL | NULL = not provided |
| source_app | text(120) NULL | |
No double counting: a health record already stored as an `imported_workouts` row is not counted again in activity
summaries (match on `source_platform` + `source_record_id`; activity spec §9).

### `activity_daily_summaries`
| user_id | uuid FK | |
|---|---|---|
| day | date | local day of the person |
| steps, distance_m, active_energy_kcal, active_minutes, resting_hr_bpm, sleep_minutes | numeric NULL | NULL = no data / not allowed (never 0 for missing) |
| sources | text[] | attribution |
| computed_at | ts | |
UNIQUE (user_id, day).

### `activity_goals`
`user_id`, `metric text CHECK in (steps, active_minutes)`, `target int4 CHECK > 0`, `period text CHECK in (daily,
weekly)`, `active bool`. Partial UNIQUE (user_id, metric, period) WHERE active.

### `health_sync_logs`
`user_id`, `platform`, `started_at`, `finished_at`, `status CHECK in (success, partial, failed)`,
`records_received int4`, `error_code text NULL` (no health values in logs). Index (user_id, started_at DESC).

### `health_sync_cursors`
`user_id`, `platform`, `data_type`, `cursor text NULL` (opaque, from the phone), `last_record_time ts NULL`.
UNIQUE (user_id, platform, data_type).

---

## 8. Nutrition (spec §16)

### `nutrition_foods` §22 — seed `foods.json foods`
| key | text UNIQUE | `paneer` |
|---|---|---|
| display_name | text(80) | |
| hindi_name | text(80) | |
| diet_tags | text[] | subset of (`veg`, `vegan`, `egg`, `non_veg`) |
| category, state | text | |
| kcal_100g, protein_g_100g, carbs_g_100g, fat_g_100g | num(6,2) | CHECK ≥ 0 |
| estimate | bool DEFAULT true | always labelled as estimates |
| source | text(600) | provenance |
| note, flag | text NULL | |
| archived_at | ts NULL | |
| i18n | jsonb | |
GIN trigram on display_name and hindi_name.

### `food_portions` (+) — `foods.json foods[].portions`
`food_id` FK CASCADE, `key text`, `label text(80)`, `grams num(7,2) CHECK > 0`, `approx bool`, `basis text`,
`flag text NULL`, `position int2`, `i18n`. UNIQUE (food_id, key).

### `meal_plans` §22 — `foods.json meal_plans.plans` (sample days, not prescriptions)
`key`, `name text(80)`, `diet_type text`, `modifiers text[]`, `sample bool DEFAULT true`, `i18n`.

### `meal_plan_items` §22
`meal_plan_id` FK CASCADE, `meal text CHECK in (breakfast, lunch, snack, dinner)`, `food_id` FK RESTRICT,
`portion_id` FK food_portions RESTRICT, `quantity num(6,2)`, `position int2`.

### `user_meals` §22 — the food log (export `food_log`)
| user_id | uuid FK CASCADE | |
|---|---|---|
| client_id | text(64) | the phone's entry id; UNIQUE (user_id, client_id) |
| eaten_on | date | the local day |
| meal | text | CHECK in (`breakfast`, `lunch`, `snack`, `dinner`) |
| food_id | uuid FK nutrition_foods RESTRICT | |
| portion_id | uuid FK food_portions RESTRICT | |
| quantity | num(6,2) | CHECK > 0 and ≤ 50 |
| grams, kcal, protein_g, carbs_g, fat_g | num(8,2) | computed on save from the food at that time (so an admin edit doesn't rewrite history) |
| logged_at | ts NULL | |
Index (user_id, eaten_on).

### `water_logs` (+) — export `water_log`
`user_id`, `day date`, `glass_ml int2 CHECK 50–1000`, `glasses int2 CHECK 0–40`. UNIQUE (user_id, day).

---

## 9. Progress, body metrics, photos (spec §18)

### `body_measurements` §22 — export `weight_log` + `measurements`
| user_id | uuid FK | |
|---|---|---|
| measured_on | date | UNIQUE (user_id, measured_on) |
| weight_kg | num(5,2) NULL | CHECK 20–400 |
| chest_cm, waist_cm, arm_cm, thigh_cm, hip_cm | num(5,1) NULL | each CHECK 10–300 |
CHECK at least one value is not NULL.

### `progress_photos` (+) — private (spec §18 "optional private progress photos"; pending.md #16)
`user_id`, `taken_on date`, `file_id uuid FK media_files`, `thumb_object_key text`. Index (user_id, taken_on DESC).
Objects live in the private bucket under `users/{user_id}/photos/`.

---

## 10. Recovery (spec §19)

### `recovery_logs` §22 — a **cache**, not user input
| user_id | uuid FK CASCADE | PK (user_id, muscle_id) |
|---|---|---|
| muscle_id | uuid FK anatomical_muscles | |
| last_trained_at | ts | latest session end with a done set for the muscle |
| load_72h | num(6,2) | done sets × role weight (primary 1.0, secondary 0.5) in the last 72 h |
| computed_at | ts | |
Rules from `progress.json recovery` (an estimate, always labelled). The status (ready / recovering / fatigued) is
computed at read time from these numbers and the current time, so the cache never shows a stale status.

---

## 11. AI coach (spec §14)

### `coach_conversations`
`user_id`, `title text(80) NULL`. Index (user_id, updated_at DESC).

### `coach_messages`
| conversation_id | uuid FK CASCADE | |
|---|---|---|
| user_id | uuid FK CASCADE | for owner checks and purge |
| role | text | CHECK in (`user`, `assistant`) |
| kind | text | CHECK in (`model`, `red_flag`, `safety`, `error`) |
| prompt_id | text(40) NULL | a suggested prompt chip (coach.json `prompts`) |
| content | text(8000) | user messages ≤ 1000 chars (API check) |
| model | text NULL | provider model id |
| tokens_in, tokens_out | int4 NULL | |
Index (conversation_id, created_at).

### `coach_usage_daily`
PK (user_id, day); `messages int4`, `tokens int4`. Mirrors the Redis counter for reporting and the monthly budget.

---

## 12. Notifications (spec §25)

### `notification_preferences` (1 : 1, `user_id` PK) — demo.json `settings.notifications`
`enabled bool DEFAULT false` (new users start off, PLAN.md v0.8), `reminder_time time NULL`,
`workout_reminders`, `scheduled_workouts`, `hydration_reminders`, `workout_completion`, `progress_reports`,
`personal_records` (all bool).

### `notifications` §22 — server-sent notifications (only if D-3 picks server push)
| user_id | uuid FK | |
|---|---|---|
| type | text | CHECK in the six notifications.json `types` |
| title_key, body_key | text | copy keys; params never hold health data (notifications.json `content_rule.no_health_data`) |
| params | jsonb | |
| status | text | CHECK in (`queued`, `sent`, `failed`, `read`) |
| scheduled_for, sent_at, read_at | ts NULL | |
Index (user_id, created_at DESC); (status, scheduled_for).

---

## 13. Subscriptions and billing (spec §26)

### `subscription_products` — seed `subscription.json plans[].prices`
`key text UNIQUE` (`monthly`, `yearly`), `plan text CHECK in ('premium')`, `period text CHECK in (month, year)`,
`play_product_id text NULL`, `app_store_product_id text NULL`, `example_amount_inr int4 NULL` (example only; real
prices are shown from the stores), `active bool`.

### `subscriptions` §22
| Column | Type | Notes |
|---|---|---|
| user_id | uuid FK CASCADE | |
| store | text | CHECK in (`google_play`, `app_store`) |
| product_id | uuid FK subscription_products | |
| status | text | CHECK in (`active`, `in_grace`, `on_hold`, `cancelled`, `expired`, `refunded`, `revoked`) |
| original_transaction_ref | text | Apple `originalTransactionId` / Google purchase token SHA-256 |
| started_at | ts | |
| current_period_end | ts | access until |
| auto_renews | bool | |
| environment | text | CHECK in (`sandbox`, `production`) |
| last_verified_at | ts | |
UNIQUE (store, original_transaction_ref). Index (user_id, status).
Premium = any row with status in (`active`, `in_grace`, `cancelled`) and `current_period_end > now()`.

### `subscription_events`
`store`, `event_id text UNIQUE` (store notification id; dedupe of webhook retries), `subscription_id uuid NULL FK`,
`event_type text`, `received_at`, `processed_at ts NULL`, `payload jsonb` (signed payload with personal fields
removed).

---

## 14. Admin

### `audit_logs` §22 — append-only
| actor_user_id | uuid NULL | no FK, so purging a user doesn't erase history |
|---|---|---|
| actor_role | text | staff role, or `user` / `system` |
| action | text(60) | `exercise.edit`, `user.suspend`, `anatomy.publish`, `config.set`, `account.delete` … |
| target_type | text(30) | |
| target_id | text(120) | key or uuid |
| target_version | int4 NULL | anatomy versions |
| details | jsonb | before/after of changed fields for content; never personal data |
| request_id | uuid NULL | |
| created_at | ts | (no updated_at) |
Indexes (created_at DESC); (target_type, target_id); (actor_user_id) come with the admin Audit screen (phase 9).
The app's DB role has INSERT + SELECT only on this table (no UPDATE/DELETE): a grant set up with the production
roles (phase 11); in dev the app owns the database. Phase 1 writes `staff.create`, `password.reset`,
`password.change`.

### `user_reports` (admin Reports; `admin_demo.json reports`)
| type | text | CHECK in (`content_error`, `bug`, `coach_answer`) |
|---|---|---|
| status | text | CHECK in (`open`, `in_review`, `resolved`) |
| reporter_user_id | uuid NULL FK users SET NULL | |
| target_type, target_id | text NULL | `exercise` / `food` / `program` + key |
| coach_message_id | uuid NULL FK coach_messages SET NULL | |
| description | text(1000) | |
| note | text(1000) NULL | resolving needs a note |
| assigned_to | uuid NULL FK users SET NULL | |
| platform, app_version | text NULL | |
| resolved_at | ts NULL | |
Index (status, created_at DESC).

### `featured_items` (admin Featured)
`slot text CHECK in (home_program, explore_exercise, nutrition_food)`, `item_key text`, `start_on date`,
`end_on date CHECK end_on >= start_on`, `EXCLUDE USING gist (slot WITH =, daterange(start_on, end_on, '[]') WITH &&)`
(no overlap in a slot).

### `app_config`
`key text PRIMARY KEY` (`coach_enabled`, `form_check_enabled`, `maintenance_message`, `min_app_version`,
`grievance_contact`, `catalog_version`), `value jsonb`, `updated_by uuid NULL`, `updated_at ts`. Each change is
audited. Until the admin saves a key, `GET /v1/meta/app-config` answers with the defaults from `admin_demo.json
app_config`, read in place at startup.

### `user_roles` — see §1. RBAC matrix is not a table: it is read from `admin_demo.json roles.matrix` (D-17 note).

---

## 15. Sync, idempotency, privacy jobs

### `idempotency_keys` — optional (see ARCHITECTURE §8)
PK (user_id, route, key); `body_sha256 bytea`, `status int2`, `created_at`. Only if Redis-only replay proves
insufficient for POSTs. Purged after 24 h.

### `data_exports`
`user_id`, `status CHECK in (queued, building, ready, failed, expired)`, `object_key text NULL`, `expires_at ts`.

### `deletion_log` — survives purge on purpose
`user_id uuid` (no FK), `scope text CHECK in ('account')`, `requested_at`, `purged_at ts NULL`. Holds no personal
data. After restoring a backup, every user id here is purged again.

---

## 16. Soft delete and retention

| Data | Delete style | Retention (proposal — final numbers are D-9) |
|---|---|---|
| Catalogue: exercises, foods, programs | **Soft** (`archived_at`) once anything personal refers to them; hard delete only while unused. Admin "delete" of a used exercise is blocked (409) — PLAN.md v0.9 locked deletes | forever |
| Muscles | never deleted | forever |
| One workout (History delete) | **Hard** delete: workout, its sets, its heart-rate summary | — |
| Counting data | `auto_reps` set to NULL on every set; kg, reps, method, confidence, corrected kept (sync_privacy.json `deletion_scopes.counting_data`) | — |
| Imported workouts | Hard delete rows + their heart-rate summaries; merged links cleared | — |
| Heart rate (switch off) | Hard delete all `heart_rate_summaries` for the user | — |
| Activity imported data | Hard delete activity_* rows, keep goals | while connected; see D-8 |
| Account | Login blocked at once; hard purge of all rows + objects within 24 h; `deletion_log` row kept | backups age out per D-9 |
| Refresh tokens | deleted 7 days after expiry | — |
| Email codes | deleted 1 day after expiry | — |
| Staging uploads | deleted after 24 h | — |
| Data exports | file deleted after 24 h, row after 30 days | — |
| health_sync_logs | 90 days | proposal |
| subscription_events | 2 years | proposal (store disputes) |
| audit_logs | 2 years (staff actions) | proposal; DPDP Rules ask for logs ≥ 1 year — confirm with legal |
| Access logs (app logs) | 30 days hot, 1 year archived if legal says so | D-9 |
| Inactive accounts | no auto-deletion proposed | D-9 |

Personal data is never soft-deleted: when a person deletes something, it goes.

---

## 17. Seed: which tables load from `fitzone-design/data/*.json`

The loader (`app/seed/`, command `python -m app.seed load`) reads the files **in place** from `SEED_DATA_DIR`
(default `../fitzone-design/data`; mounted read-only in Docker). It never copies them into the backend repo.

Rules:
- Validate every file first with Pydantic models; any error → nothing is written.
- Upsert by `key`. A row that an admin has edited (`updated_by IS NOT NULL`) is **not** overwritten; the loader
  reports it as "kept admin edit".
- Rows are never deleted by the loader; missing ones are reported.
- One transaction for the whole load; bumps `app_config.catalog_version`.
- Hindi overlays merge into `i18n.hi` by id.
- `--with-demo` (dev and staging only, refused when `ENV=prod`) also loads the sample people and history.

| File | Table(s) | Notes |
|---|---|---|
| `muscle_groups.json` | `muscle_groups` | |
| `muscles.json` | `anatomical_muscles`, `muscle_related` | |
| `equipment.json` | `equipment` | |
| `workout_categories.json` | `workout_categories` | |
| `exercises.json` | `exercises`, `exercise_equipment`, `exercise_media` (two `pending` slots each) | status `published`; `media` is null in all rows today, so no media is invented |
| `exercise_muscles.json` | `exercise_muscles` | contribution NULL |
| `programs.json` | `workout_plans` (kind `program`, status `published`), `workout_plan_routines`, `workout_plan_exercises`, `workout_plan_schedule` | |
| `foods.json` | `nutrition_foods`, `food_portions`, `meal_plans`, `meal_plan_items` | estimates flag kept |
| `anatomy_manifest.json` | `anatomy_bodies`, `anatomy_models` (placeholder v1, `current`), `anatomy_meshes`, `anatomy_model_structures` | `placeholder=true`, no GLB file |
| `subscription.json` | `subscription_products` | example prices flagged; store product ids come from env (D-4) |
| `admin_demo.json` | `app_config` defaults (`app_config`), `featured_items` (real ids) | `users`, `admin_staff`, `reports`, `subscribers`, `audit_log`, `analytics` are **sample** → only with `--with-demo`. `roles.matrix` → read by `core/permissions.py` at startup; `upload_limits` → config defaults (D-14) |
| `i18n/hi_IN/*.json` | `i18n` columns of the tables above | |
| `demo.json` | only with `--with-demo`: the demo user (email `demo@example.com`, see below), profile, goals, settings, history as `user_workouts`/sets, measurements, custom routine, favourites | demo password from env `DEMO_PASSWORD`, never from the JSON in staging |

Read at runtime as **rules** (not tables): `coach.json` (red-flag/safety patterns, prompts, access),
`progress.json` (recovery and PR rules), `sync_privacy.json` (export whitelist, deletion scopes, logging never-list),
`wearables.json` (duplicate rule, data types), `onboarding.json` (`program_matching`), `notifications.json`
(types, content rule), `calculators.json` (not used by the server — calculators run on the phone).

Not used by the server: `copy_*.json` (app copy), `camera_counting.json`, `motion_counting.json`,
`counting_quality.json`, `home.json` (phone-side rules). The demo address `demo@workoutiq.app` may be a real domain
(pending.md open question) — the dev seed uses `demo@example.com` instead.

---

## 18. ER diagram (main relationships)

```mermaid
erDiagram
  users ||--o| profiles : has
  users ||--o| user_goals : has
  users ||--o| user_settings : has
  users ||--o| user_roles : "staff role"
  users ||--o{ refresh_tokens : signs_in
  users ||--o{ auth_identities : links
  users ||--o{ user_consents : accepts

  muscle_groups ||--o{ anatomical_muscles : groups
  anatomical_muscles ||--o{ muscle_related : related
  exercises ||--o{ exercise_muscles : targets
  anatomical_muscles ||--o{ exercise_muscles : worked_by
  exercises ||--o{ exercise_equipment : needs
  equipment ||--o{ exercise_equipment : used_in
  exercises ||--o{ exercise_media : slots
  exercise_media ||--o{ media_files : versions
  anatomy_bodies ||--o{ anatomy_models : versions
  anatomy_models ||--o{ anatomy_meshes : manifest
  anatomy_models ||--o{ anatomy_model_structures : maps
  anatomy_meshes ||--o| anatomy_model_structures : mapped
  anatomical_muscles ||--o{ anatomy_model_structures : shown_by

  workout_categories ||--o{ workout_plans : categorises
  workout_plans ||--o{ workout_plan_routines : contains
  workout_plan_routines ||--o{ workout_plan_exercises : lists
  exercises ||--o{ workout_plan_exercises : in
  workout_plans ||--o{ workout_plan_schedule : week
  users ||--o{ workout_plans : "custom routines"
  users ||--o{ favorite_exercises : likes

  users ||--o{ user_workouts : logs
  user_workouts ||--o{ workout_exercises : has
  workout_exercises ||--o{ workout_sets : has
  exercises ||--o{ workout_exercises : done_as
  users ||--o{ heart_rate_summaries : "if switch on"
  user_workouts ||--o| heart_rate_summaries : summary
  users ||--o{ imported_workouts : imports
  imported_workouts }o--o| user_workouts : overlaps
  users ||--o{ progress_records : PRs

  users ||--o{ connected_health_sources : connects
  users ||--o{ activity_records : activity
  users ||--o{ activity_sessions : activity
  users ||--o{ activity_daily_summaries : activity
  users ||--o{ activity_goals : goals

  nutrition_foods ||--o{ food_portions : portions
  meal_plans ||--o{ meal_plan_items : items
  users ||--o{ user_meals : eats
  nutrition_foods ||--o{ user_meals : logged
  users ||--o{ water_logs : drinks
  users ||--o{ body_measurements : measures
  users ||--o{ progress_photos : photos
  users ||--o{ recovery_logs : cache

  users ||--o{ coach_conversations : chats
  coach_conversations ||--o{ coach_messages : messages
  users ||--o| notification_preferences : prefs
  users ||--o{ notifications : receives
  users ||--o{ push_devices : devices
  subscription_products ||--o{ subscriptions : product
  users ||--o{ subscriptions : pays
  subscriptions ||--o{ subscription_events : events
  users ||--o{ user_reports : reports
  users ||--o{ data_exports : exports
```

---

## 19. Table count

Spec §22's 31 (with `workout_history` as a view) + 38 more = 69 tables / views (`idempotency_keys` optional),
created by about one Alembic migration per build phase (BUILD_PLAN.md). Spec §22 checklist:

users ✓ · profiles ✓ · user_goals ✓ · muscle_groups ✓ · anatomical_muscles ✓ · anatomy_models ✓ ·
anatomy_meshes ✓ · anatomy_model_structures ✓ · exercises ✓ · exercise_muscles ✓ · exercise_equipment ✓ ·
exercise_media ✓ · equipment ✓ · workout_plans ✓ · workout_plan_exercises ✓ · user_workouts ✓ ·
workout_exercises ✓ · workout_sets ✓ · workout_history ✓ (view) · favorite_exercises ✓ · nutrition_foods ✓ ·
meal_plans ✓ · meal_plan_items ✓ · user_meals ✓ · body_measurements ✓ · progress_records ✓ · recovery_logs ✓ ·
notifications ✓ · subscriptions ✓ · user_roles ✓ · audit_logs ✓
