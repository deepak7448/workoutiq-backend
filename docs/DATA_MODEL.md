# workoutIQ backend: data model

Status: **§1 and the `audit_logs` / `configuration` (then `app_config`) tables of §14 are built (phase 1, migration `0001`); §2, §3
(without `favorite_exercises`), the catalogue half of §8, `subscription_products`, `featured_items` and
`profiles.active_plan_id` are built (phase 2, migration `0002`); §4 except `heart_rate_summaries`, and
`recovery_logs` are built (phase 3, migration `0003`; `recovery_logs` dropped again by `0007`); `heart_rate_summaries`, §5 and the
import branch of `workout_history` are built (phase 4a, migration `0004`); §6 `connected_health_sources` and §7
are built (phase 4b, migration `0005`, D-8 option A); `favorite_exercises`, `user_goals`, `user_meals`,
`water_logs`, §9 and the phase 5 `configuration` keys are built (phase 5, migrations `0006`–`0007`); §11 (phase 6,
`0008`), §12 (phase 7, `0009`) and §13 `subscriptions` / `subscription_events` (phase 8, `0010`; fix round 1 `0011`; fix round 2 `0012`) are built; the
phase 9 admin tables and columns (`user_reports`, `updated_by`, `anatomy_meshes.position`, `admin_edited_at`,
the `audit_logs` trigger) are built (`0013`–`0015`); the 3D model tables are removed again (`0021`, DECISIONS
D-22: the phone and the admin ship the 3D body themselves); `position` on the muscles, exercises, equipment,
categories and the mapping keeps the seed files' order (`0022`, D-22); muscle groups have their icon texts (`0023`); a progress photo is the phone's `client_uuid` (`0025`); exercises have the types stretching and cardio (`0026`); the rest is plan.** PostgreSQL 16. Every change goes
through an Alembic migration. Date: 2026-12-15.

**Migration numbers (2026-12-16):** the first 27 migrations (`0000`–`0026`) were replaced by one, `0001`
(`alembic/versions/0001_initial_schema.py`), which builds the same schema (user decision, before any deploy). The
numbers in this document and in BUILD_PLAN.md / DECISIONS.md name those old steps: they say when a thing was added,
not a file you can find today. **Again on 2026-12-23** (user, D-23): `0002`–`0008` (change-email codes, food
preferences, water target / saved muscles, meal plans, saved programs / program days, the admin sign-in data step,
English only) were folded into `0001`; a schema dump of both is the same. The live database is emptied first. New
migrations go on from `0002`.

Spec §22 lists 31 tables; 28 are here under the same names (marked **§22**). The other three (`anatomy_models`,
`anatomy_meshes`, `anatomy_model_structures`) were removed in `0021` (user decision 2026-12-12, D-22). Tables the other sources need are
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
| Catalogue ids | Catalogue rows have a UUID `id` **and** a `key text UNIQUE NOT NULL CHECK (key ~ '^[a-z0-9_]+$')` holding the id from `fitzone-design/data` (`flat_bench_press`, `pectoralis_major_clavicular`). The API shows `key` as the public `id`, because the phone, the admin and the apps' 3D mesh names all use these ids today (AGENTS.md "Muscle IDs … One ID per structure, everywhere"). Foreign keys use the UUID. **D-17: default taken in phase 2.** |
| Language | English only (user, 2026-12-23): `0008` dropped the Hindi `i18n` columns and `nutrition_foods.hindi_name`. |
| Owner | Private rows have `user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE` and an index starting with `user_id`. |
| Row-level security | On for **every** table in `public`, `alembic_version` too, with **no policies** (`0008`, security review H1, 2026-12-27). It shuts out Supabase's Data API roles (`anon`, `authenticated`), which `0008` also strips of every right, now and by default for later tables. The owner (migrations) isn't subject to it and the server's logins have BYPASSRLS (`scripts/db_roles.py`): owner-only access is still the repositories' `user_id` filter. Views run as the caller (`security_invoker`). A new table's migration runs `ALTER TABLE … ENABLE ROW LEVEL SECURITY` (`tests/integration/test_rls.py` fails otherwise). |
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
| restored_at | ts NULL | `0024`: when the database was last restored from a backup with this account in it; written for every account by `scripts/after_restore.py`, read in `GET /v1/me` (API.md §4.6 item 11) |

Indexes: unique(email), (created_at, id) for the admin Users list. No index on (status) or (last_active_at): the
list's filters on them stay at or under 45 ms p95 at 100k users without one (2026-12-25), and an index on
last_active_at would turn its hourly update into a non-HOT write.

### `user_roles` §22
Staff roles only (everyone is a `user` without a row).
| Column | Type | Notes |
|---|---|---|
| user_id | uuid UNIQUE FK users CASCADE | one staff role per person (admin_demo.json) |
| role | text NOT NULL | CHECK in (`admin`, `content_editor`, `support`) |
| granted_by | uuid NULL FK users SET NULL | indexed (FK; a deleted granter sets NULL) |
| notifications_seen_at | timestamptz NULL | when they last marked the admin's notifications seen; newer ones are unread (migration 0004, 2026-12-25). The notifications themselves are not stored: they are read from `user_reports` and `media_uploads` (API.md §19 "Top bar"). Goes with the role row (CASCADE); staff operational data, not in the person's export |

### `auth_identities` (Google / Apple sign-in; pending.md #13)
| user_id | uuid FK | |
|---|---|---|
| provider | text | CHECK in (`google`, `apple`) |
| subject | text(255) | the provider's stable user id (`sub`) |
UNIQUE (provider, subject); index (user_id).

### `refresh_tokens` (spec §27 rotation; **one row per user**, one device at a time — ARCHITECTURE §6.2)
| Column | Type | Notes |
|---|---|---|
| user_id | uuid UNIQUE FK CASCADE | one row per user, across clients (user decision 2026-12-10) |
| family_id | uuid NOT NULL | new on every sign-in (the `fam` claim) |
| client | text | CHECK in (`mobile`, `admin`); the client of the current sign-in |
| token_hash | bytea NOT NULL | SHA-256 of the live refresh token's id; tokens are never stored. The token it replaced is recognised through its derived successor (15 s after `rotated_at`), so one hash is enough (user decision 2026-12-10) |
| rotated_at | ts NULL | last real rotation |
| expires_at | ts NOT NULL | the sign-in's end: 30 days after a phone sign-in, 7 days after an admin sign-in; not extended by refresh |
| revoked_at | ts NULL | logout, reset, theft, suspension |
| created_at | ts | the sign-in |
| last_used_at | ts | last refresh |
No `updated_at`. Built by the phase 1 migration `0001` (edited in place before any deploy). Index (expires_at)
(`0017`): the nightly purge deletes rows `retention.refresh_token_days` after it.

### `email_codes` (the OTP codes; rules in ARCHITECTURE §6.1 "OTP codes")
| Column | Type | Notes |
|---|---|---|
| user_id | uuid FK CASCADE | |
| purpose | text | CHECK in (`verify_email`, `reset_password`, `change_email` (`0002_change_email_codes`)) |
| code_hmac | bytea | HMAC-SHA256(`OTP_PEPPER`, `purpose:user_id:code`; `change_email`: `purpose:user_id:new_email:code`); the code itself is never stored |
| expires_at | ts | 10 min after sending |
| attempts | int2 DEFAULT 0 | max 5; claimed before each compare, then the code is dead |
| used_at | ts NULL | set when used, and when a newer code for the same user + purpose is sent |
| created_at | ts | no `updated_at` |
Index (user_id, purpose, created_at): verify reads the newest code. Index (expires_at) (`0017`): the nightly
purge deletes rows `retention.email_code_days` after it.

### `profiles` §22 (1 : 1 with users; `user_id` is the primary key)
| Column | Type | Notes |
|---|---|---|
| user_id | uuid PK FK CASCADE | |
| full_name | text(80) NULL | onboarding `full_name` |
| date_of_birth | date NULL | 18+ check at register |
| height_cm | num(4,1) NULL | CHECK 50–272 |
| gender | text NULL | CHECK in (`male`, `female`, `prefer_not_to_say`); optional, the answer as given (onboarding.json); formulas use only male/female and treat the rest as not known (PLAN.md decision 9) |
| anatomical_model | text NOT NULL DEFAULT 'male' | CHECK in (`male`, `female`) |
| units | text NOT NULL DEFAULT 'kg' | CHECK in (`kg`, `lb`) (onboarding.json weight units) |
| avatar_object_key | text NULL | private bucket |
| active_plan_id | uuid NULL FK workout_plans SET NULL, indexed | export `active_program_id`. Added with `workout_plans` (phase 2/5), not in `0001` |

### `user_goals` §22 (1 : 1; `user_id` PK) — the onboarding answers
| goal | text | onboarding `goal` values |
|---|---|---|
| experience | text | CHECK in (`beginner`, `intermediate`, `advanced`) |
| activity_level | text NULL | |
| days_per_week | int2 | CHECK 1–7 |
| workout_minutes | int2 | CHECK 10–240 |
| equipment_preset | text | |
| equipment_ids | text[] | equipment keys (the API's name; built in phase 5 as `equipment_ids`, not `equipment_keys`); checked against `equipment.key` by the service |
| diet_type | text | CHECK in (`vegetarian`, `non_vegetarian`, `vegan`) (three options, pending.md decision 8) |
| diet_modifiers | text[] | CHECK: any of `high_protein`, `budget_friendly`, `quick_easy`, `low_carb`, `low_fat` (`0003_food_preferences`) |

### `user_settings` (1 : 1; `user_id` PK) — export group "other settings"
| theme | text DEFAULT 'dark' | CHECK in (`dark`, `light`, `system`) |
|---|---|---|
| language | text DEFAULT 'en' | CHECK `= 'en'` (English only, `0008`; kept because the phone sends it) |
| hr_to_account | bool NOT NULL DEFAULT false | "Save heart rate to your account" (sync_privacy.json `hr_sync.default` false) |
| hr_to_account_changed_at | ts NULL | |
| activity_to_account | bool NOT NULL DEFAULT false | "Save activity to your account" (D-8 option A, phase 4b): activity is stored only while on; off deletes day totals, sessions and connections (goals stay) |
| activity_to_account_changed_at | ts NULL | |
| water_target_glasses | int2 NULL | CHECK 1–60; the person's own target in glasses of 250 ml, NULL = the app's suggestion (`0004`) |
| saved_muscles | text[] NOT NULL DEFAULT '{}' | CHECK at most 200; muscle keys, oldest first. Export key `saved_muscles` (`0004`) |
| meal_plans | jsonb NOT NULL DEFAULT '{}' | CHECK an object; plan key → meal key → the person's changed, removed or own meal (`schemas/me.py` PlanEdits). Export key `meal_plans` (`0005`) |
| saved_programs | text[] NOT NULL DEFAULT '{}' | CHECK at most 200; program keys, oldest first. Export key `saved_programs` (`0006`) |
| program_days | jsonb NOT NULL DEFAULT '{}' | CHECK an object; program key → weekday → routine key, no key = rest day (`schemas/me.py` ProgramDays). Export key `program_days` (`0006`) |

### `user_consents` (DPDP notice)
| kind | text | CHECK in (`terms`, `privacy_notice`, `heart_rate`, `activity`). `heart_rate` and `activity` are written only by their switches (C8, `activity_to_account`): on appends a row with `HEART_RATE_NOTICE_VERSION` / `ACTIVITY_NOTICE_VERSION`, off sets `withdrawn_at` on the open one; `POST /v1/me/consents` takes the first two only |
|---|---|---|
| version | text(20) | version of the text accepted |
| accepted_at | ts | |
| withdrawn_at | ts NULL | set when the consent is withdrawn (heart-rate switch off); the row stays as the record |
Index (user_id, kind).

---

## 2. Catalogue (muscles, groups, equipment, exercises, mappings, media)

**`position int4 NOT NULL DEFAULT 0`** on `anatomical_muscles`, `exercises`, `equipment`, `workout_categories`
and `exercise_muscles` (`0022`, user decision 2026-12-12, D-22): the row's index in its seed file, written by
the seed; the public lists and `GET /v1/catalog` sort by it. In `exercise_muscles` it is the index in the whole
`exercise_muscles.json` (the file isn't in exercise order). A new admin exercise gets max + 1. A saved mapping
(under the `admin:exercises` lock) reuses the exercise's own positions, lowest first, in the order sent, so a
seed exercise keeps its place and saving again never grows the numbers; only rows beyond the exercise's old
count get max + 1, … (`int4`, so years of edits can't overflow it). The default only serves code from before
`0022` during a rolling deploy. No index: these tables hold under 500 rows.

### `muscle_groups` §22 — seed `muscle_groups.json`
| key | text UNIQUE | `chest`, `back`, … |
|---|---|---|
| display_name | text(60) UNIQUE | admin rename keeps it unique |
| group_word | text(40) | |
| icon, icon_label | text(300) NULL, text(80) NULL | the group's glyph described for whoever draws it (English only), and its screen-reader label; `0023`, which also fills them from the seed files. NULL on a group made in the admin |
| sort_order | int2 | `order` in JSON |
| custom | bool DEFAULT false | created in the admin (only these can be deleted, and only when empty) |
| updated_by, admin_edited_at | uuid NULL FK users SET NULL, ts NULL | see `exercises` (`0013`, `0015`) |
| archived_at | ts NULL | an admin delete archives the group (`0015`); its name stays taken |

### `anatomical_muscles` §22 — seed `muscles.json`
| key | text UNIQUE | spec §6 id = the base name of the apps' 3D meshes |
|---|---|---|
| display_name, common_name | text(120) | |
| group_id | uuid FK muscle_groups RESTRICT | |
| location, primary_function | text(600) | |
| secondary_function | text(600) NULL | NULL for 3 muscles in the data |
| layer | text | CHECK in (`superficial`, `deep`) |
| views | text[] | subset of (`front`, `back`, `left`, `right`) |
No delete endpoint: muscles are never deleted (admin `types.ts` muscles.deleteGroup note). Index (group_id).

### `muscle_related` — `muscles.json related`
PK (muscle_id, related_muscle_id), both FK anatomical_muscles CASCADE; CHECK (muscle_id <> related_muscle_id);
`position int2` (the seed's list order, which the API keeps). No id/timestamps.

### `equipment` §22 — seed `equipment.json`
`key`, `display_name text(60)`.

### `workout_categories` (spec §12; seed `workout_categories.json`)
`key`, `name text(60)`, `description text(300)`, `level text`, `days_per_week int2`, `equipment_note text(200)`.

### `exercises` §22 — seed `exercises.json`
| Column | Type | Notes |
|---|---|---|
| key | text UNIQUE | `flat_bench_press` |
| slug | text UNIQUE | `flat-bench-press` |
| name | text(80) | |
| category | text | one of the exercise categories (`chest`, `back`, … ) |
| description | text(600) | |
| difficulty | text | CHECK in (`beginner`, `intermediate`, `advanced`) |
| exercise_type | text | CHECK in (`compound`, `isolation`, `stretching`, `cardio`) (`0026`). Only the first two are strength exercises (`STRENGTH_TYPES`): stretching and cardio add no volume, records, estimated 1RM, recovery load or coach training facts |
| equipment_match | text | CHECK in (`all`, `any`) |
| unlisted_equipment | text(120) NULL | |
| starting_position, breathing | text(600) | |
| movement_steps, common_mistakes, safety | text[] | |
| recommended_sets, recommended_reps, recommended_rest | text(40) | as written ("3–4", "8–12") |
| status | text DEFAULT 'draft' | CHECK in (`draft`, `published`); seed rows are `published` |
| updated_by | uuid NULL FK users SET NULL | the staff member who last edited it (NULL once that account is purged) |
| admin_edited_at | ts NULL | set by every admin write (edit, publish, delete); NULL = untouched seed row, which the seed may update (§17). Not `updated_by`: a purged staff account would blank that and reopen the row to the seed (`0015`) |
| archived_at | ts NULL | soft delete (§15): every admin delete |
Indexes: GIN `name gin_trgm_ops`; (status, category); (difficulty).

### `exercise_equipment` §22 — `exercises.json equipment_ids`
PK (exercise_id, equipment_id); FKs CASCADE / RESTRICT; `position int2` (the seed's list order, which the API
keeps). Index (equipment_id).

### `exercise_muscles` §22 — seed `exercise_muscles.json` (spec §10)
| exercise_id | uuid FK exercises CASCADE | |
|---|---|---|
| muscle_id | uuid FK anatomical_muscles RESTRICT | |
| role | text | CHECK in (`primary`, `secondary`) |
| contribution | num(3,2) NULL | spec §10 "where supported by validated content"; no data has it yet, so NULL |
PK (exercise_id, muscle_id). Index (muscle_id, role) for "exercises for this muscle". Publish rule: ≥1 primary
(admin `exercises.publish`). Like the other pure link tables (`exercise_equipment`, `muscle_related`,
`workout_plan_schedule`) it has no id or timestamps.

### `exercise_media` §22 — one row per exercise per kind (the admin's media "slot")
| exercise_id | uuid FK CASCADE | |
|---|---|---|
| kind | text | CHECK in (`image`, `video`) |
| status | text DEFAULT 'pending' | CHECK in (`pending`, `ready`, `failed`) — "Demo video, pending" until a real file exists (CLAUDE.md "no invented exercise media") |
| current_file_id | uuid NULL FK media_files SET NULL | |
UNIQUE (exercise_id, kind).

### `media_files` — every uploaded version of a media slot (admin `MediaFileVersion`)
| exercise_media_id | uuid FK CASCADE | NOT NULL since `0021` (the 3D model owner column went) |
|---|---|---|
| version | int4 | per slot, never reused |
| bucket, object_key | text | `private` (the private bucket) for now; keys `exercises/{exercise uuid}/{kind}/{uuid}.webp\|mp4` |
| file_name | text(200) | made by the server (`flat_bench_press_video_v2.mp4`): no uploaded name is taken or kept (user rule 2026-12-10) |
| content_type | text | of the kept (re-encoded) file: `image/webp`, `video/mp4` |
| size_bytes | int8 | |
| width_px, height_px | int4 NULL | images |
| duration_s | num(6,2) NULL | video |
| sha256 | bytea | of the kept file |
| uploaded_by | uuid NULL FK users SET NULL | |
UNIQUE (exercise_media_id, version).

### `media_uploads` — staging for every upload (admin media, progress and profile photos)
| user_id | uuid FK CASCADE | the uploader |
|---|---|---|
| client_uuid | uuid NULL | the phone's id of a progress photo (`0025`); null for the others |
| purpose | text | CHECK in (`exercise_image`, `exercise_video`, `progress_photo`, `profile_photo`) (`anatomy_glb` dropped in `0021`) |
| target_ref | jsonb | e.g. `{"exercise": "face_pull", "kind": "video"}` |
| declared_type | text | only signs the presigned PUT; the bytes decide (ARCHITECTURE §11a). No file name is stored (`declared_name` dropped in `0007`) |
| declared_size | int8 | |
| staging_key | text | `staging/{uuid}` in the private bucket; "" for a photo sent straight to the API, whose row lives only while it is checked |
| status | text | CHECK in (`awaiting_upload`, `pending`, `ready`, `rejected`, `expired`) (`0007`) |
| reason | text NULL | why it was rejected, an `ErrorCode` (`file_type_not_allowed`, `file_too_large`, `file_unreadable`, `file_has_hidden_content`, `upload_failed`); was `failure_key`, whose `errors.` prefix `0007` strips |
| result | jsonb NULL | checks done (type, size, pixels, length) |
| expires_at | ts | 1 h for `awaiting_upload` |
UNIQUE (user_id, client_uuid): one upload per photo at a time; deleting the photo or the avatar deletes its rows.
Index (expires_at): the nightly purge deletes rows of any status `retention.staging_upload_hours` after it, with
their staging files (`0017`; replaced the unused (status, expires_at)).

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
| source_routine_ref | text(64) NULL | a routine copied from a program routine: that routine's key (`0007`) |
| tz_offset_min | int2 NULL | custom routines: the offset the phone sent `created_at` with, so it is returned as sent; CHECK −1080…1080 (`0007`) |
| name | text(80) | |
| category_id | uuid NULL FK workout_categories | |
| level | text NULL | |
| weeks | int2 NULL | |
| days_per_week | int2 NULL | |
| access | text DEFAULT 'free' | CHECK in (`free`, `premium`) (spec §26) |
| description | text(600) NULL | |
| status | text DEFAULT 'draft' | programs: draft/published; custom routines: always `published` |
| archived_at | ts NULL | an admin delete (§15) |
| updated_by, admin_edited_at | uuid NULL FK users SET NULL, ts NULL | see `exercises` (`0013`, `0015`) |
CHECKs: `kind='program'` ⇒ `owner_user_id IS NULL AND key IS NOT NULL` and `category_id`, `level`,
`days_per_week`, `description` NOT NULL (the public ProgramCard never has them null); `kind='custom_routine'` ⇒
`owner_user_id IS NOT NULL AND client_id IS NOT NULL`. Partial UNIQUE (owner_user_id, client_id). Index (kind, status).

### `workout_plan_routines` (+) — a routine inside a plan
| plan_id | uuid FK workout_plans CASCADE | |
|---|---|---|
| key | text NULL | program routines: `fb_a`, `ul_upper_a` (workouts point at these); partial UNIQUE (key) |
| name | text(80) | |
| focus | text(60) | |
| estimated_minutes | int2 | |
| position | int2 NULL | UNIQUE (plan_id, position) DEFERRABLE INITIALLY DEFERRED, so the seed can reorder routines in one transaction; NULL exactly when archived (CHECK `position_if_live`, `0016`) |
| archived_at | timestamptz NULL | a program routine removed in the admin or dropped from the files: archived, never deleted, so its key stays taken (logged workouts keep it as `routine_ref`); hidden from every program view; the seed never revives or moves one (`0016`) |

### `workout_plan_exercises` §22
| routine_id | uuid FK workout_plan_routines CASCADE | |
|---|---|---|
| exercise_id | uuid NULL FK exercises RESTRICT | blocks deleting an exercise a program/routine uses (PLAN.md v0.9 "Locked deletes") |
| user_exercise_id | uuid NULL FK user_exercises | a custom routine's own exercise (`0002`); CHECK `one_exercise`: exactly one of the two. Index |
| position | int2 | UNIQUE (routine_id, position) |
| sets | int2 | CHECK 1–20 |
| reps | text(40) | target as written, "5–8", "20–45 s" (two rows are 21 characters, so 40 like `recommended_reps`) |
| rest_s | int2 | CHECK 0–900 |
| notes | text(200) NULL | |
| target_kg | num(6,2) NULL | custom routines carry a kg |
| superset | int2 NULL | custom routines: rows with the same number are one superset; CHECK `superset_range` 1–50 (`0009_supersets`) |
Index (exercise_id) for usage checks.

### `workout_plan_schedule` (+) — the week
PK (plan_id, weekday); `weekday text CHECK in (mon…sun)`; `routine_id uuid NULL FK workout_plan_routines CASCADE`
(NULL = rest day).

### `favorite_exercises` §22
PK (user_id, exercise_id); `created_at`. Export key `favourites`. Own exercises are favourited on their own row
(`user_exercises.favorited_at`); the list is both, newest first.

### `user_exercises` (+) — a person's own exercises (`0002`, 2026-12-24; API.md §7a)
| Column | Type | Notes |
|---|---|---|
| user_id | uuid FK users CASCADE | owner only |
| client_uuid | uuid | the phone's id; UNIQUE (user_id, client_uuid) (serves the list too); named `custom:<client_uuid>` |
| name | text(80) | |
| equipment_id | uuid FK equipment RESTRICT | index |
| exercise_type | text | CHECK in the catalogue's types |
| unit | text | CHECK in (`reps`, `time`) |
| favorited_at | ts NULL | a favourite since then |
| deleted_at | ts NULL | deleted by the person while a workout or routine still names it; the nightly purge erases it once nothing does |

### `user_exercise_muscles` (+)
PK (user_exercise_id CASCADE, muscle_id FK anatomical_muscles RESTRICT, index); `role` (`primary` / `secondary`),
`position`. One primary, up to 10 secondary. Progress and recovery read these like `exercise_muscles`.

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
| tz_offset_min | int2 NOT NULL | the offset the phone sent, for the export round-trip. CHECK −1080–1080 (±18 h) |
| duration_s | int4 NOT NULL | CHECK 1–86 400 (so "end after start", gym guide §10) |
| notes | text(2000) NULL | |
| received_at | ts NOT NULL DEFAULT now() | last time the phone sent it |
UNIQUE (user_id, client_uuid). Index (user_id, started_at, id) for history pages (read backwards for newest first).
No `ended_at` column: Postgres refuses a generated column of `timestamptz + interval` (not immutable), and nothing
reads it yet; compute `started_at + duration_s` where needed.
Merged-import link: kept on the import row (`imported_workouts.overlaps_workout_client_uuid` +
`duplicate_choice='merge'`), matched with `(user_id, client_uuid)`; export builds `merged_import_id` from it.

### `workout_exercises` §22
| user_workout_id | uuid FK user_workouts CASCADE | |
|---|---|---|
| exercise_id | uuid NULL FK exercises RESTRICT | resolved from the payload's `exercise_id` key; unknown key → 422 |
| user_exercise_id | uuid NULL FK user_exercises | for `custom:<uuid>` (`0002`); CHECK `one_exercise`: exactly one of the two. Index |
| position | int2 | order in the payload, 0-based; UNIQUE (user_workout_id, position). Index (exercise_id) for the RESTRICT check |
| superset | int2 NULL | rows of one workout with the same number are one superset, stored as sent; CHECK `superset_range` 1–50 (`0009_supersets`) |

### `workout_sets` §22 — the per-set record (PLAN.md milestone 1, gym guide §8)
| Column | Type | Notes |
|---|---|---|
| user_workout_id | uuid FK CASCADE | for the per-workout unique |
| workout_exercise_id | uuid FK workout_exercises CASCADE | |
| client_uuid | uuid NULL | UNIQUE (user_workout_id, client_uuid). NULL only for a skipped set (the phone sends none); CHECK (client_uuid IS NOT NULL OR NOT done) |
| position | int2 | set number in the exercise, 1-based |
| kg | num(6,2) NOT NULL | CHECK 0–1000. Per dumbbell; bodyweight = 0 (demo.json conventions) |
| reps | int4 NULL | CHECK 0–3600. Seconds for timed exercises ("20–45 s"), so the upper bound is an hour |
| done | bool NOT NULL | CHECK (done = (reps IS NOT NULL)) — a skipped set has no reps, a done set always has them |
| method | text NOT NULL DEFAULT 'manual' | CHECK in (`manual`, `camera`, `imu`, `watch`, `fused`) |
| confidence | num(4,3) NULL | CHECK 0–1 |
| corrected | bool NOT NULL DEFAULT false | |
| auto_reps | int4 NULL | CHECK 0–3600. The count before the person's correction; deletable on its own (`DELETE /v1/me/auto-reps`) |
Index (workout_exercise_id, position). No raw camera or motion data, ever (gym guide §10, §12).
The `warmup` column added by `0002` was dropped by `0003_drop_warmup` (user removed warm-up sets, 2026-12-24): every done set counts.

### `heart_rate_summaries` (+) — `PUT /v1/heart-rate/{kind}/{id}`; only while `hr_to_account` is on
| Column | Type | Notes |
|---|---|---|
| user_id | uuid FK CASCADE | |
| subject_kind | text | CHECK in (`workout`, `imported`) — the contract's `{kind}` |
| subject_ref | text(270) | `{id}`: the workout's client_uuid (lower-case text), or `{source_platform}:{source_record_id}` for an import (so one record id on two platforms is two rows) |
| average_bpm | int2 | CHECK 25–250 |
| max_bpm | int2 | CHECK 25–250 AND max_bpm >= average_bpm |
| device_name | text(248) NULL | the name as shown, never the address (wearables.json); 248 is Bluetooth's own limit |
UNIQUE (user_id, subject_kind, subject_ref): also how a workout or an import finds its summary. Index (user_id,
created_at, id) for `GET /v1/me/heart-rate` pages. Stored by reference only (phase 4a): the phone may send a summary
before or after the workout or import itself (the sync pass sends workouts, then deletions, then heart rate), and
every match includes `user_id`, so no foreign key to `user_workouts` / `imported_workouts` is needed and none can
point at another person's row. C3 deletes a workout's summary by its ref; C5 deletes the `imported` ones and those
of workouts an import was merged into. Retention: until the person deletes it (one workout, C5, C7, switch off) or
the account (user decision 2026-12-10, D-16). A `workout` summary whose workout hasn't arrived within 30 days is
removed by the nightly purge (security review L2; phase 11, migration `0020`: partial index
`ix_heart_rate_summaries_workout_created_at (created_at) WHERE subject_kind = 'workout'`).

### `workout_history` §22 — a **view**, not a table
`CREATE VIEW workout_history AS` the user's `user_workouts` UNION ALL the `imported_workouts` that are shown in
History (choice `keep_both`, or no choice and no overlap — a merged or undecided overlapping one stays out, as on the
phone), with a `source` column (`app` / `imported`); an import's `name` is its `type` key and its counts are 0. One copy of each workout, one
place to page through history. `security_invoker = true` (`0008`): it reads with the caller's rights. Built in phase 3 over `user_workouts` only (`source = 'app'`,
`exercise_count`, `set_count` = done sets, by correlated counts that use the per-workout unique indexes); phase 4a
adds the import branch.

### `progress_records` §22 — personal records (progress.json `strength.personal_records`)
| user_id | uuid FK CASCADE | |
|---|---|---|
| exercise_id | uuid NULL FK exercises RESTRICT | |
| user_exercise_id | uuid NULL FK user_exercises CASCADE | an own exercise's records (`0002`); CHECK `one_exercise`; UNIQUE (user_id, user_exercise_id, record_type); index |
| record_type | text | CHECK in (`heaviest_set`, `best_e1rm`, `most_reps_bodyweight`) |
| value | num(7,2) | kg, e1RM (estimate, Epley) or reps |
| kg, reps | num(6,2), int4 | the set that made it |
| workout_set_id | uuid FK workout_sets CASCADE | |
| achieved_at | ts | |
UNIQUE (user_id, exercise_id, record_type). Index (workout_set_id), index (exercise_id) for the RESTRICT check. Rebuilt by the `refresh_progress_records` job
after each workout change (derived data; never typed in), under a per-user advisory lock. Rules mirror the phone's
`progress_math.dart`: per exercise block of done sets; an all-0 kg block counts only `most_reps_bodyweight`; e1RM only
for 1–12 reps (`progress.json valid_reps`); a record moves only when strictly beaten.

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
| overlaps_workout_client_uuid | uuid NULL | the logged workout it overlaps (≥50 % of the shorter one, wearables.json `duplicate_rule`), by the phone's client_uuid. Not a FK (phase 4a): the import may reach the server before its workout; matched with `(user_id, client_uuid)`, so only ever the caller's own |
UNIQUE (user_id, source_platform, source_record_id). Index (user_id, started_at, id) for list and History pages
(read backwards for newest first). Retention: until the person deletes it (C5) or the account.
Imports have no sets: they never change strength progress, PRs or recovery (`wearables.dart` ImportedWorkout doc).

---

## 6. Devices and connections

### `connected_health_sources` (activity spec §6) — phase 4b
| user_id | uuid FK CASCADE | |
|---|---|---|
| platform | text | CHECK in (`health_connect`, `healthkit`) |
| status | text | CHECK in (`connected`, `disconnected`) |
| granted_types | text[] | what the person allowed, wearables.json data type ids: `workouts_read`, `workouts_write`, `heart_rate_read`, and for activity `steps_read`, `distance_read`, `active_energy_read`, `exercise_duration_read`, `sleep_read`. An activity upload row of a type not in it is rejected. A disconnect without `delete_data` empties it |
| last_sync_at | ts NULL | the last accepted activity sync from this platform |
UNIQUE (user_id, platform) (also the index for the person's list). Written only while `activity_to_account` is on
(`PUT /v1/health-connections/{platform}`); deleted when the switch goes off and by a disconnect with `delete_data`.
Today the phone also keeps its own copy of the connection (sync_privacy.json "device connections").

Push device tokens are **not** stored (DECISIONS D-3 = A: the phone schedules every notification itself).
Bluetooth heart-rate devices are **not** stored on the server (wearables.dart `PairedDevice`: "kept on this phone
only").

---

## 7. Activity (activity spec §6; phase 4b, DECISIONS D-8 option A)

Option A (decided 2026-12-10): the server keeps **only daily totals and sessions**, never the health app's raw
records, and only while `user_settings.activity_to_account` is on. Kept until the person deletes them (one
platform with a disconnect, `DELETE /v1/activity/imported-data`, the switch off) or the account. Dropped from the
plan for option A: `activity_records` (raw records), `health_sync_logs` (the server only sees successful uploads;
`connected_health_sources.last_sync_at` is the last success) and `health_sync_cursors` (the phone keeps its
platform checkpoints; a repeat upload of a day just replaces it). No worker job: the phone sends the platform's
own daily totals, so there is nothing left to aggregate (`aggregate_activity_daily` dropped).

### `activity_daily_summaries` — one metric's total for one local day
| Column | Type | Notes |
|---|---|---|
| user_id | uuid FK CASCADE | |
| day | date | the person's local day, as the phone sent it |
| metric | text | CHECK in (`steps`, `distance`, `active_energy`, `exercise_duration`, `sleep_duration`) |
| value | num(9,2) | CHECK ≥ 0, in the stored unit: steps count, distance m, active energy kcal, durations min (conversions in API.md §9). Never NULL: **no data is no row**, so a 0 is a real zero (activity spec §3) |
| source_platform | text | CHECK in (`health_connect`, `healthkit`): who sent it last (attribution; what a disconnect with `delete_data` removes) |
UNIQUE (user_id, day, metric) — the upload's dedupe key (a repeat replaces; last upload wins, also across
platforms) and the index for daily, weekly and monthly reads. Heart rate and resting heart rate are **not** stored
here: heart rate on the server stays under its own switch (D-16).

### `activity_sessions`
| Column | Type | Notes |
|---|---|---|
| user_id | uuid FK CASCADE | |
| source_platform, source_record_id | text, text(255) | UNIQUE (user_id, source_platform, source_record_id): the dedupe key |
| session_type | text | CHECK in (`walking`, `running`, `cycling`, `other`); strength workouts are imports (§5) |
| started_at, `tz_offset_min` int2 | ts | the offset decides the session's local day. No `end_time` (started_at + duration_s; see §4 on generated columns) |
| duration_s | int4 | CHECK 1–86 400 |
| distance_m, active_energy_kcal | num(9,2) NULL | CHECK ≥ 0. NULL = not provided |
| source_app | text(120) NULL | "Recorded by" |
Index (user_id, started_at, id): the session list (newest first, keyset) and the weekly/monthly windows. No
heart rate (D-16). No double counting: a session with the same (user, platform, record id) as an
`imported_workouts` row is left out of the summaries (activity spec §9; matched with NOT EXISTS on the imports'
unique key).

### `activity_goals`
`user_id`, `metric text CHECK in (steps, active_minutes)`, `target int4 CHECK 1–1 400 000` (the API checks the
per-metric, per-period limit), `period text CHECK in (daily, weekly)`, `active bool DEFAULT true`. Partial UNIQUE
(user_id, metric, period) WHERE active (`POST` upserts on it); index (user_id) for the list. Kept when the switch
goes off and on disconnect (the person's own settings).

---

## 8. Nutrition (spec §16)

### `nutrition_foods` §22 — seed `foods.json foods`
| key | text UNIQUE | `paneer` |
|---|---|---|
| display_name | text(80) | |
| diet_tags | text[] | subset of (`veg`, `vegan`, `egg`, `non_veg`) |
| category, state | text | |
| kcal_100g, protein_g_100g, carbs_g_100g, fat_g_100g | num(6,2) | CHECK ≥ 0 |
| estimate | bool DEFAULT true | always labelled as estimates |
| source | text(600) | provenance |
| note, flag | text NULL | |
| archived_at | ts NULL | an admin delete (§15) |
| updated_by, admin_edited_at | uuid NULL FK users SET NULL, ts NULL | see `exercises` (`0013`, `0015`) |
GIN trigram on display_name.

### `food_portions` (+) — `foods.json foods[].portions`
`food_id` FK CASCADE, `key text`, `label text(80)`, `grams num(7,2) CHECK > 0`, `approx bool`, `basis text`,
`flag text NULL`, `position int2`. UNIQUE (food_id, key).

### `meal_plans` §22 — `foods.json meal_plans.plans` (sample days, not prescriptions)
`key`, `name text(80)`, `diet_type text`, `modifiers text[]`, `sample bool DEFAULT true`.

### `meal_plan_items` §22
`meal_plan_id` FK CASCADE, `meal text CHECK in (breakfast, lunch, snack, dinner)`, `food_id` FK RESTRICT,
`portion_id` FK food_portions RESTRICT, `quantity num(6,2)`, `position int2`. UNIQUE (meal_plan_id, meal,
position) (the seed upserts by it).

### `user_meals` §22 — the food log (export `food_log`)
| user_id | uuid FK CASCADE | |
|---|---|---|
| client_id | text(64) | the phone's entry id; UNIQUE (user_id, client_id) |
| eaten_on | date | the local day |
| meal | text | CHECK in (`breakfast`, `lunch`, `snack`, `dinner`) |
| food_id | uuid NULL FK nutrition_foods RESTRICT | |
| portion_id | uuid NULL FK food_portions RESTRICT | |
| user_food_id | uuid NULL FK user_foods | an own food (`0002`); CHECK `one_food`: a catalogue food and portion, or an own food. Index |
| own_portion | text NULL | the own food's portion: CHECK in (`g`, `serving`) |
| quantity | num(6,2) | CHECK > 0 and ≤ 1000 (units of the portion; grams for the `g` portion, up to 1000 g; phase 5 widened it from ≤ 50) |
| grams, kcal, protein_g, carbs_g, fat_g | num(8,2) | computed on save from the food at that time (so an admin edit doesn't rewrite history); grams CHECK > 0 and ≤ 10000 |
| logged_at | ts NULL | |
Index (user_id, eaten_on).

### `user_foods` (+) — a person's own foods (`0002`, 2026-12-24; API.md §10a)
| Column | Type | Notes |
|---|---|---|
| user_id | uuid FK users CASCADE | owner only |
| client_uuid | uuid | UNIQUE (user_id, client_uuid); named `custom:<client_uuid>` |
| name | text(80) | |
| kcal_100g | num(5,2) | CHECK 0–900 |
| protein_g_100g, carbs_g_100g, fat_g_100g | num(5,2) | CHECK 0–100 |
| serving_label | text(40) NULL | |
| serving_grams | num(6,2) NULL | CHECK > 0 and ≤ 2000; both serving columns set or neither |
| deleted_at | ts NULL | deleted while the food log still names it; the nightly purge erases it once nothing does |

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
`user_id`, `client_uuid uuid` (the phone's id; `0025`, earlier photos took their own `id`), `taken_on date`, `object_key text`, `thumb_object_key text`, `width_px`, `height_px`, `size_bytes`.
UNIQUE (user_id, client_uuid). Index (user_id, taken_on, id) (keyset, newest first). Objects live in the private
bucket under `users/{user_id}/photos/{client_uuid}.webp` (earlier ones keep the keys on their row). `client_uuid`
has a `gen_random_uuid()` default only for the release before `0025`, which runs next to it during a deploy. Built in phase 5 without the planned `file_id FK media_files`: that table's
one-owner CHECK fits catalogue media, and a photo needs only its two keys.

---

## 10. Recovery (spec §19)

No table. `GET /v1/recovery` works the status out on each read with one SQL aggregate over the person's
workouts (`repositories/progress.py muscle_loads`), because `load_72h` depends on the time of the read and a
stored value goes stale as hours pass. Spec §22's `recovery_logs` cache was made by `0003` and, never filled,
dropped by `0007` (user decision 2026-12-10); a cache comes back only if the read gets slow. Rules from
`progress.json recovery` (an estimate, always labelled).

---

## 11. AI coach (spec §14)

Built in migration `0008_coach` (phase 6, DECISIONS D-2).

### `coach_conversations`
`user_id`, `title text(80) NULL` (the first question's first 80 characters; NULL when the first message was
self-harm, whose words are never stored). Index (user_id, updated_at, id): the
list's keyset, latest first.

### `coach_messages`
| conversation_id | uuid FK CASCADE | |
|---|---|---|
| user_id | uuid FK CASCADE | for owner checks and purge |
| role | text | CHECK in (`user`, `assistant`) |
| kind | text | CHECK in (`model`, `self_harm`, `red_flag`, `safety`, `error`); the fixed kinds are coach.json `fixed_reply_order` (startup refuses a group not in the CHECK) |
| prompt_id | text(40) NULL | a suggested prompt chip (coach.json `prompts`) |
| content | text(8000) | user messages ≤ 1000 chars (API check); `''` for a `self_harm` user message (decision E: only the helpline reply is kept) |
| model | text NULL | provider model id |
| tokens_in, tokens_out | int4 NULL | the provider's counts; when they never came (hang-up, failure) a worst case: one token per character in, `coach.max_output_tokens` out |
| created_at | ts | `clock_timestamp()`, so a question and its fixed reply saved in one transaction keep their order |
Index (conversation_id, created_at, id): the messages' keyset, newest first. Index (user_id): account deletion.
A user message's `kind` is how it was answered (`model`, a fixed kind, or `error`). A question to the model is
saved as `error` and becomes `model` when its answer is kept, so a failed answer, a hang-up before the first
word or a stream that never ran leaves no lone question in the model's history. An answer without a word is
not stored. `model` marks AI-written text (the app labels it).

### `coach_usage_daily`
PK (user_id, day) (UTC day); `messages int4` (model answers), `fixed_replies int4` (fixed replies stored that day,
capped at `coach.fixed_replies_per_day` the same way), `tokens int4` (in + out),
`cost_inr numeric(12,4)` (each answer priced with `coach.price_per_mtok_*` when it ended). It is the truth for the
daily cap (one `INSERT … ON CONFLICT DO UPDATE … WHERE messages < cap`, so parallel requests can't pass it; no
Redis counter) and for `/v1/ai-coach/usage`. An account deletion takes its rows with it.

### `coach_spend_monthly`
PK `month date` (the UTC month's first day); `cost_inr numeric(12,4)`. Everyone's coach cost for the month: the
monthly budget reads this one row. Added to in the same transaction as `coach_usage_daily.cost_inr`
(`INSERT … ON CONFLICT DO UPDATE`). No user id, so it is not personal data and an account deletion leaves the
month's spend as it was.

---

## 12. Notifications (spec §25)

### `notification_preferences` (1 : 1, `user_id` PK FK CASCADE) — phone `SettingsService.notifications`, demo.json `settings.notifications`
Built in phase 7 (migration `0009`). `enabled bool NOT NULL DEFAULT false` (new users start off, PLAN.md v0.8),
`reminder_time time NOT NULL` (the phone's local time; the API shows it as `"HH:MM"`), `workout_reminders`,
`scheduled_workouts`, `hydration_reminders`, `workout_completion`, `progress_reports`, `personal_records` (all
`bool NOT NULL`, one per notifications.json type), `created_at`, `updated_at`. Written only by
`PUT /v1/notifications/preferences` (one `INSERT … ON CONFLICT (user_id) DO UPDATE`); until then there is no row
and GET answers the new-user defaults (copy_profile.json `settings_defaults.new_user.notifications`, read at
start-up) with `saved: false`. The primary
key is the only index (every read is by `user_id`). Personal data: exported and deleted in phase 10.

Not built (DECISIONS D-3 = A, user 2026-12-11): the `notifications` table (server-sent notifications) and
`push_devices`. The phone schedules and sends all six types itself, so nothing about them reaches the server.

---

## 13. Subscriptions and billing (spec §26)

### `subscription_products` — seed `subscription.json plans[].prices`
`key text UNIQUE` (`monthly`, `yearly`), `plan text CHECK in ('premium')`, `period text CHECK in (month, year)`,
`play_product_id text NULL`, `app_store_product_id text NULL`, `example_amount_inr int4 NULL` (example only; real
prices are shown from the stores), `active bool`. The two store ids come from env `PLAY_PRODUCT_IDS` /
`APPSTORE_PRODUCT_IDS` (`{"monthly": "…"}`), written by `make seed`; the catalogue loader never touches them.

### `subscriptions` §22
| Column | Type | Notes |
|---|---|---|
| user_id | uuid FK CASCADE | owner |
| store | text | CHECK in (`google_play`, `app_store`) |
| product_id | uuid FK subscription_products RESTRICT | indexed |
| status | text | CHECK in (`active`, `in_grace`, `on_hold`, `cancelled`, `expired`, `refunded`, `revoked`) |
| original_transaction_ref | text(64) | Apple `originalTransactionId` / SHA-256 hex of the Google purchase token (the raw token is never stored) |
| started_at | ts | |
| current_period_end | ts | access until |
| auto_renews | bool | |
| environment | text | CHECK in (`sandbox`, `production`) |
| last_verified_at | ts | the database time the store was asked for the answer on the row (or a refund / revocation arrived); an older answer is dropped |
UNIQUE (store, original_transaction_ref): one purchase, one account (a second account gets 409). Index
(user_id, status), which the Premium check uses; index (store, current_period_end) for the hourly reconcile;
partial index `ix_subscriptions_lapse_sweep` (store, current_period_end) WHERE status IN (`active`, `in_grace`,
`cancelled`) for the lapse sweep (`0012`; it never reads the ended rows). Plus `id`, `created_at`, `updated_at`.
Premium = any row with status in (`active`, `in_grace`, `cancelled`) and `current_period_end > now()`; a row with
`environment = sandbox` (a store test purchase: App Review, license testers) counts on dev and staging, and on the
live server only for the accounts in `configuration.sandbox_purchase_accounts` (§14).
Writes to one purchase take a transaction-scoped advisory lock on (store, ref), so a verify and a notification
about it never pass each other. A `refunded` / `revoked` row leaves that status only when the store reports a
paid period ending after the refunded one (both stores; a Google resubscription is a new token, so a new row); a
`refunded` App Store row also on Apple's REFUND_REVERSED (the store's answer applies again).

### `subscription_events`
`id`, `store`, `event_id text(128) UNIQUE` (Pub/Sub `messageId` / Apple `notificationUUID`; dedupe of webhook
retries), `subscription_id uuid NULL FK CASCADE` (indexed; null when no account has verified the purchase yet),
`ref text(64) NULL` (the purchase it names, as `subscriptions.original_transaction_ref`; index (store, ref): a
verify finishing after a revocation arrived applies it), `event_type text(64)` (Google `subscription` /
`subscription_revoked` / `voided_purchase` / `other`, Apple's notification type),
`received_at`, `processed_at ts NULL` (set when the row was updated from it), `payload jsonb`: only the store's
type numbers or Apple's subtype (`{"notification_type": 3}`, `{"subtype": "AUTO_RENEW_DISABLED"}`), never a token,
transaction id or personal field (`ref` holds the same hash / id as the subscription row). No `created_at` / `updated_at` (append-only).
Index (received_at) (`0017`): the nightly purge deletes rows older than `retention.store_events_months`.

---

## 14. Admin

### `audit_logs` §22 — append-only
| actor_user_id | uuid NULL | no FK, so purging a user doesn't erase history |
|---|---|---|
| actor_role | text | staff role, or `user` / `system` |
| action | text(60) | `exercise.edit`, `user.suspend`, `config.set`, `account.delete` … (rows from the removed 3D model screens, `anatomy.*`, stay) |
| target_type | text(30) | |
| target_id | text(120) | key or uuid |
| target_version | int4 NULL | media versions (and 3D model versions in rows written before `0021`) |
| details | jsonb | before/after of changed fields for content; never personal data |
| request_id | uuid NULL | |
| created_at | ts | (no updated_at) |
Index (created_at, id) for the admin Audit list (keyset, newest first; `0013`). Index `ix_audit_logs_target_type_target_id_created_at`
(target_type, target_id, created_at) `WHERE action <> 'user.view'` for a user page's Recent activity (one account's
newest entries; page openings, most of the rows, are never shown there; `0005`, 2026-12-25). No index on actor_user_id: nothing filters by it.
Append-only in the database: a `BEFORE UPDATE OR DELETE` trigger raises (`0015`), whatever the role, except a
DELETE of a row older than `interval '2 years'` (`0017`, D-9): the floor is in the database, so no setting or
bug can delete younger history; the nightly purge deletes rows older than `retention.audit_log_months` (≥ 24).
A `BEFORE TRUNCATE` statement trigger refuses TRUNCATE (`0018`), which row triggers don't see. The table's owner
can still disable triggers, so production splits the roles (phase 11, pending.md): migrations run as the owner;
the app's role gets SELECT, INSERT and DELETE on this table (DELETE for the nightly purge, which the trigger limits
to rows over 2 years old), never TRUNCATE or ownership. In dev the app owns the database. Phase 1 writes `staff.create`, `password.reset`,
`password.change`, `email.change`. The admin's user page (2026-12-25) writes `user.role` (details `{from, to}`, the
two roles) and `user.password_reset` (no details).

### `user_reports` (admin Reports; `admin_demo.json reports`)
| type | text | CHECK in (`content_error`, `bug`, `coach_answer`) |
|---|---|---|
| status | text | CHECK in (`open`, `in_review`, `resolved`) |
| reporter_user_id | uuid NULL FK users SET NULL | |
| target_type, target_id | text NULL | `exercise` / `food` / `program` + key |
| coach_message_id | uuid NULL FK coach_messages SET NULL | |
| description | text(1000) | |
| note | text(1000) NULL | resolving needs a note |
| assigned_to | uuid NULL FK users SET NULL | indexed (`0015`): deleting a staff account sets it to NULL |
| platform, app_version | text NULL | `android` / `ios`, "1.4.0" |
| resolved_at | ts NULL | |
Index (status, created_at), plus reporter_user_id and coach_message_id (FK lookups). Migration 0013 (2026-12-11).
A report outlives its reporter (`reporter_user_id` NULL); its description is personal data for phase 10's export
and deletion.

### `featured_items` (admin Featured)
`slot text CHECK in (home_program, explore_exercise, nutrition_food)`, `item_key text`, `start_on date`,
`end_on date CHECK end_on >= start_on`, `EXCLUDE USING gist (slot WITH =, daterange(start_on, end_on, '[]') WITH &&)`
(no overlap in a slot).

### `configuration` (was `app_config`; renamed by migration `0006`, rows kept)
`key text PRIMARY KEY CHECK (key IN (…))` (`ck_configuration_key`), `value jsonb`, `updated_by uuid NULL`,
`updated_at ts`. Which settings are keys and which stay code: docs/CONFIGURATION.md. The keys are `ConfigKey` (`app/models/configuration.py`), the single list in code; a test
compares it with the CHECK, and a new key needs a one-line migration. **Every key has a row** (user decision
2026-12-10): seeded with its default by `ensure_config_defaults` (one `INSERT … ON CONFLICT (key) DO NOTHING`, at
API startup and in `make seed`; `updated_by` NULL), and admin edits update it. A saved value is never overwritten;
a deleted row comes back on the next start; a new key gets its row on the next deploy. The `admin_sign_in` key (staff "Remember me",
`0006`) was removed by the user on 2026-12-26: `0007` deletes its row and drops it from the CHECK.

| Key | Value | Who reads it |
|---|---|---|
| `coach_enabled`, `form_check_enabled` | bool | phone (`/v1/meta/app-config`); coach |
| `maintenance_message` | text, ≤ `maintenance_message_max_chars`, no hidden characters (ARCHITECTURE §15) | phone |
| `min_app_version` | text matching `min_app_version_pattern` | phone |
| `grievance_contact` | null (not set) or `{officer_name, email, privacy_notice_version, breach_contact_email}` (D-11, decided 2026-12-12; was text, never set); admin-editable, can't be cleared once set; **ENV=prod refuses to start while null** (`python -m app.seed --set grievance_contact '{…}'` sets it first) | phone (without `breach_contact_email`); the breach runbook |
| `retention` | `{audit_log_months, store_events_months, export_file_hours, export_row_days, staging_upload_hours, refresh_token_days, email_code_days}`, inside `limits_ranges.retention`; default 24 / 24 / 24 / 30 / 24 / 7 / 1 (D-9, decided 2026-12-12; `0017` adds the key) | the nightly `purge_expired`; server only |
| `catalog_version` | int (default 0 = never seeded), bumped by the seed only (never the admin) | catalogue ETags |
| `client_names` | `{mobile, admin}`, each 1 to `client_name_max_chars` characters matching `client_name_pattern` (letters, marks, digits, space and `( ) ' ’ -`) | server only: the "new sign-in" email |
| `limits` | `{workout: {max_kg, max_reps, max_duration_s, max_exercises, max_sets_per_exercise}, daily: {workouts, health_uploads, new_activity_sessions, new_meals, new_photos}}`, each inside `limits_ranges` (`0007` adds `new_meals` 200 and `new_photos` 20 to a saved row) | `workout`: server and phone; `daily`: server only, except `new_photos` (public, for the phone's photo check) |
| `image_sizes` | `{photo_max_side, thumb_side, avatar_side, webp_quality}`, inside `limits_ranges.image_sizes`, thumb below photo; default 2048 / 400 / 512 px, quality 85 (60–95) | the upload worker (new uploads only) |
| `plans` | `{limits_enabled, free_routines, free_progress_ranges}`: `limits_enabled` bool (default false: the plan limits refuse nobody, D-24; a row saved before it existed reads as false); `free_routines` inside `limits_ranges.plans` (default 3); `free_progress_ranges` a list of `week` / `month` / `year`, at least one, no repeats (default week, month) (D-19) | premium programs, routines and progress; public |
| `uploads` | `{photo_max_mb, max_photos_total}`, inside `limits_ranges.uploads` (1–5 MB, 100–2000 photos); default 5 / 1000 | upload start; public |
| `coach` | `{daily_messages, fixed_replies_per_day, max_output_tokens, monthly_budget_inr, price_per_mtok_in_inr, price_per_mtok_out_inr}`, inside `limits_ranges.coach` (1–100, 10–200, 200–2000, 100–50,000, 1–5000, 1–5000); default 30 / 50 / 800 / 5000 / 60 / 80, the two prices placeholders (D-2; `0008` adds the key) | the coach; server only (the phone reads `/v1/ai-coach/usage`) |
| `own_items` | `{max_foods, max_exercises}`: own foods / exercises kept per person, default 200 / 100, inside `limits_ranges.own_items` (10–1000 / 10–500) (`0002`, 2026-12-24) | 422 `too_large` on a new one past it (lowering it deletes nothing); server only; admin-editable |
| `sandbox_purchase_accounts` | a list of user ids (lowercase uuid text), at most `sandbox_purchase_accounts_max` (50), no repeats; default `[]` (`0011` adds the key; user decision 2026-12-11) | the live server (ENV=prod): whose store sandbox purchases give Premium; ignored on dev and staging; server only; admin-editable |

Defaults and rules (`limits_ranges` `{min, max}` per limit, the max-chars values, the version and client-name
patterns) are defined once in code, `CONFIG_DEFAULTS` and `CONFIG_RULES` in `app/schemas/meta.py`; the admin
reads the rules from `GET /v1/admin/config`. `admin_demo.json app_config` repeats them only for the admin's demo
mode, and a test fails if the two differ (the code wins; content-curator updates the file). A saved row wins when it
passes its type (`CONFIG_TYPES` in `app/schemas/meta.py`); a saved value that doesn't (or an object's missing,
unknown or failing field) keeps the default and logs `configuration_invalid` with the key, never the value. Each
API process caches the checked values for 60 s. Each admin change is audited (`config.set`, old and new value:
settings, not personal data).

### `user_roles` — see §1. RBAC matrix is not a table: it is read from `admin_demo.json roles.matrix` (D-17 note).

---

## 15. Sync, idempotency, privacy jobs

### `idempotency_keys` — optional (see ARCHITECTURE §8)
PK (user_id, route, key); `body_sha256 bytea`, `status int2`, `created_at`. Only if Redis-only replay proves
insufficient for POSTs. Purged after 24 h.

### `data_exports` (`0017`)
`id`, `user_id uuid FK CASCADE` (indexed), `status text CHECK in (queued, building, ready, failed, expired)`
(default queued), `object_key text NULL` (`exports/{user_id}/{id}.zip`, set when ready), `expires_at ts NULL`
(ready + `retention.export_file_hours`), `created_at`, `updated_at`. Partial unique index (user_id) WHERE status
IN (queued, building): one running export per person, also under a race. Partial index (expires_at) WHERE status =
ready (the purge marks them `expired` and deletes the file); index (created_at) (the purge deletes rows after
`retention.export_row_days`, and fails exports still running after 1 h, `LOST_EXPORT_HOURS`; a `ready` row is never deleted, only once
the file sweep has made it `expired`).

### `deletion_log` — survives purge on purpose (`0017`)
`id`, `user_id uuid UNIQUE` (no FK), `scope text CHECK in ('account')` (default account), `requested_at` (default
now), `purged_at ts NULL`, `purge_attempts int` (default 0, `0019`). Holds no personal data. Written when the account
closes (the person or the admin); `purged_at` set when `purge_account` finished. Partial index (purge_attempts,
requested_at) WHERE purged_at IS NULL: the nightly sweep re-runs purges requested over an hour ago that didn't
finish, fewest attempts first, and counts each attempt, so one that keeps failing goes behind newer ones. After restoring a backup, every user id here is
purged again (docs/runbooks/restore.md).

---

## 16. Soft delete and retention

Built in phase 10: the nightly `purge_expired` (`app/services/retention.py`, 21:41 UTC) applies the server's
periods from the `retention` setting (D-9, decided 2026-12-12), 1000 rows per statement, one commit each.
Unfinished account purges run first; each account and each sweep is isolated (a failure is rolled back, logged at
error level and tried again the next night), and once all have run the job fails naming them (`PurgeFailed`). Rows
that point at a file (uploads, export files) lose the file first, then the row; when storage refuses part of a
batch, each file is tried alone and only the rows whose files went are removed.

| Data | Delete style | Retention (D-9, decided 2026-12-12) |
|---|---|---|
| Catalogue: exercises, foods, programs, muscle groups | **Soft** (`archived_at`) for every admin delete (user decision 2026-12-11): keys are never reused, history keeps pointing at the row and the seed never revives it. Admin "delete" of an exercise a program or routine uses, or of a featured item, is blocked (409) — PLAN.md v0.9 locked deletes | forever |
| Muscles | never deleted | forever |
| One workout (History delete) | **Hard** delete: workout, its sets, its heart-rate summary | kept until the person deletes it or the account (user decision 2026-12-10). A `workout` heart-rate summary whose workout hasn't arrived within 30 days is removed by the nightly purge (accepted 2026-12-10, security review L2; built in phase 11, migration `0020`) |
| Counting data | `auto_reps` set to NULL on every set; kg, reps, method, confidence, corrected kept (sync_privacy.json `deletion_scopes.counting_data`) | — |
| Imported workouts | Hard delete rows (notes, merge choices and overlaps go with them) + their heart-rate summaries and those of the workouts they were merged into (C5) | kept until the person deletes them or the account (user decision 2026-12-10) |
| Heart rate (switch off, or C7) | Hard delete all `heart_rate_summaries` for the user, in the switch's own transaction | kept until the person deletes them (also: one workout, C5, switch off) or the account (user decision 2026-12-10, D-16) |
| Activity (day totals, sessions, connections) | Hard delete; goals kept. Switch off: all; disconnect with `delete_data`: that platform's; `DELETE /v1/activity/imported-data`: day totals and sessions | kept until the person deletes them or the account (user decision 2026-12-10, D-8 option A) |
| Own exercises and foods (`0002`) | Hard delete when nothing names it; one a workout, custom routine or food log entry still names is marked `deleted_at` (hidden, not counted against the cap) and the nightly purge (`unused_own_exercises`, `unused_own_foods`) erases it once nothing does | kept until the person deletes them or the account |
| Coach chats | Hard delete: one conversation (API.md §13) or all of them (`DELETE /v1/me/coach-chats`, phase 10 fix round 1); messages go with their conversation | kept until the person deletes them or the account |
| Account | Login blocked at once and a notice emailed; `purge_account` (queued at once; the nightly sweep retries) deletes every row and object; their reports stay without `description` and the staff `note` (user decision 2026-12-12); `deletion_log` row kept | backups age out: 14 days daily, weekly dumps 30 days (phase 11) |
| Refresh tokens | deleted `refresh_token_days` (7) after expiry | config `retention` |
| Email codes | deleted `email_code_days` (1) after expiry | config |
| Staging uploads | rows and files deleted `staging_upload_hours` (24) after the PUT window; bucket rule `staging/` 1 day (phase 11). One still `pending` 1 h after its check was queued is rejected first (`upload_failed`; an empty media slot shows `failed`) | config; the 1 h is code (`STUCK_UPLOAD_HOURS`) |
| Data exports | file deleted after `export_file_hours` (24; bucket rule `exports/` 1 day, phase 11), row after `export_row_days` (30) | config |
| subscription_events | `store_events_months` (24) | config (store disputes) |
| audit_logs | `audit_log_months` (24, at least 24: the database refuses younger, `0017`, and any TRUNCATE, `0018`) | config; DPDP Rules ask for logs ≥ 1 year |
| Deleted storage object versions | 30 days | bucket rule (phase 11) |
| Access logs (app logs) | 30 days searchable, then 1 year archive-only (user decision 2026-12-12) | the log host (phase 11) |
| Inactive accounts | **never deleted automatically** | user decision 2026-12-12 |

Personal data is never soft-deleted: when a person deletes something, it goes.

---

## 17. Seed: which tables load from `fitzone-design/data/*.json`

The loader (`app/seed/`, command `make seed` = `python -m app.seed`; `--check` only validates; `--with-demo`) reads the files from `SEED_DATA_DIR`
(default `seed_data/`, the backend's own copy of `fitzone-design/data`; built into the Docker images). `fitzone-design/data` stays the
source: after a change there, `make seed-sync` refreshes the copy, and `tests/unit/test_seed_copy.py` fails while the two differ
(user decision 2026-12-18).

Rules:
- Validate every file first with Pydantic models; any error → nothing is written.
- Upsert by `key`, touching only rows whose values differ, so a re-run reports "0 inserted, 0 updated, 0
  removed". A row that an admin has edited or deleted (`admin_edited_at IS NOT NULL`, migration 0015: `exercises`, `muscle_groups`,
  `anatomical_muscles`, `workout_plans`, `nutrition_foods`; the last four since migration
  0013) is **not** overwritten, nor are its child rows (equipment and muscles, related muscles, routines and
  schedule, portions); the loader reports it as "kept admin edit".
- Catalogue rows are never deleted by the loader; ones missing from the files are reported. The child rows of a
  seeded parent (an exercise's equipment and muscles, a muscle's related list, a program's routines, routine
  exercises and schedule, a food's portions, a meal plan's items) follow the files exactly,
  removals included. Exception: a program routine the files drop is archived, not deleted (its key stays
  taken), and a routine key another program owns (or an archived one) is left alone and reported.
- One transaction for the whole load; bumps `configuration.catalog_version` (an integer) only when something
  changed.
- `featured_items` are loaded only into an empty table: once there, they belong to the admin.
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
| `anatomy_manifest.json` | — (not read: the phone and the admin bundle the 3D body and its manifest, D-22) | |
| `subscription.json` | `subscription_products` | example prices flagged; store product ids come from env (D-4) |
| `admin_demo.json` | `featured_items` (real ids); `app_config` only repeats the code's configuration defaults and rules (a test keeps them equal) | `users`, `admin_staff`, `reports`, `subscribers`, `audit_log`, `analytics` are **sample** → only with `--with-demo`. `roles.matrix` → read by `core/permissions.py` at startup; `upload_limits` → config defaults (D-14) |
| `demo.json` | only with `--with-demo`: the demo user (email `demo@example.com`, see below), profile, goals, settings, history as `user_workouts`/sets, measurements, custom routine, favourites | demo password from env `DEMO_PASSWORD`, never from the JSON. **Phase 2 loads the verified account, profile (name, units, active program) and settings**; history (phase 3), measurements, goals, custom routine and favourites (phase 5) come with their tables |

Read at runtime as **rules** (not tables): `coach.json` (self-harm/red-flag/safety patterns, prompts, access),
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
  user_workouts ||--o| heart_rate_summaries : "summary (by client_uuid)"
  imported_workouts ||--o| heart_rate_summaries : "summary (by platform:record id)"
  users ||--o{ imported_workouts : imports
  imported_workouts }o--o| user_workouts : "overlaps (by client_uuid)"
  users ||--o{ progress_records : PRs

  users ||--o{ connected_health_sources : connects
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

  users ||--o{ coach_conversations : chats
  coach_conversations ||--o{ coach_messages : messages
  users ||--o| notification_preferences : prefs
  subscription_products ||--o{ subscriptions : product
  users ||--o{ subscriptions : pays
  subscriptions ||--o{ subscription_events : events
  users ||--o{ user_reports : reports
  users ||--o{ data_exports : exports
```

---

## 19. Table count

**59 tables / views** (`idempotency_keys` optional): spec §22's 31 (with `workout_history` as a view) + 35 more
(already without the three activity tables D-8 option A dropped) = 66, less `notifications` and `push_devices` (not
built, D-3 = A) and the five 3D model tables (`anatomy_bodies`, `anatomy_models`, `anatomy_meshes`,
`anatomy_model_structures`, `anatomy_no_mesh_decisions`; removed in `0021`, D-22). Created by about one Alembic migration per build phase (BUILD_PLAN.md). Spec §22 checklist:

users ✓ · profiles ✓ · user_goals ✓ · muscle_groups ✓ · anatomical_muscles ✓ · anatomy_models, anatomy_meshes,
anatomy_model_structures (removed in `0021`: the 3D body ships in the apps, D-22) · exercises ✓ · exercise_muscles ✓ · exercise_equipment ✓ ·
exercise_media ✓ · equipment ✓ · workout_plans ✓ · workout_plan_exercises ✓ · user_workouts ✓ ·
workout_exercises ✓ · workout_sets ✓ · workout_history ✓ (view) · favorite_exercises ✓ · nutrition_foods ✓ ·
meal_plans ✓ · meal_plan_items ✓ · user_meals ✓ · body_measurements ✓ · progress_records ✓ · recovery_logs (dropped, computed on read) ·
notifications (not built: D-3 = A, the phone sends them; preferences in `notification_preferences`) · subscriptions ✓ · user_roles ✓ · audit_logs ✓
