# workoutIQ backend: decisions needed from you

Status: **open.** Date: 2026-12-10. Each item has options and a recommendation. "Needed by" is the first build
phase that can't finish without the answer ([BUILD_PLAN.md](BUILD_PLAN.md)). Items marked **account** need you to
sign up for or set up something, which Claude can't do.

Already decided (not asked again): stack per spec §2 (FastAPI, PostgreSQL, Redis; no Firebase as the backend);
sessions are local-first on the phone (2026-12-09); activity data only from Health Connect / HealthKit; Bluetooth
heart-rate straps and phone-on-arm curl counting stay (2026-12-10); 18+ only; English only (Hindi removed by the user, 2026-12-23).

## Top 5 (blocking the first phases or with cost/legal weight)

| # | Question | Recommendation | Needed by |
|---|---|---|---|
| D-20 | Where does the backend code live (git, GitHub)? | **Decided 2026-12-12: option A**, its own private GitHub repo; CI checks out `fitzone-design` at a pinned commit (the user creates both repos) | Phase 0 |
| D-21 | Who sets the password of an unverified sign-up? | **Decided 2026-12-10: the code screen (option A, generalised)** | Phase 1 |
| D-5 | Email provider for sign-up codes and resets | **SMTP, provider-neutral, decided 2026-12-10; provider and copy still open.** Amazon SES in Mumbai if hosting on AWS, else Resend or Postmark | Phase 1 (staging) |
| D-1 | Hosting and data region | **Changed 2026-12-18: FastAPI Cloud + Supabase (Postgres, Storage) + Redis Cloud, jobs inside the API** (the AWS Mumbai plan of 2026-12-12 is on hold) | Phase 11 |
| D-2 | AI provider, model and monthly budget for the coach | one provider behind our own interface; a hard monthly cap | Phase 6 |
| D-4 | Payments | **Decided 2026-12-11:** Google Play Billing + App Store in-app purchase only | Phase 8 |

---

## D-1. Hosting and data region — **account**

**Changed (user, 2026-12-18): FastAPI Cloud for the API, Supabase for PostgreSQL and file storage (its S3 API),
Redis Cloud for Redis; the background jobs run inside the API process** (`JOBS_MODE=inline`, ARCHITECTURE §10.2),
because FastAPI Cloud runs only a web app. The timed jobs are started by an outside scheduler through
`POST /api/v1/internal/cron/{job}`; without a video encoder service, admin video uploads are refused. This
supersedes the AWS plan below for now (`infra/` and docs/DEPLOY.md stay, unused). Still open: the data region
of each service, and Supabase-specific settings. File types are sniffed by `puremagic` (pure Python) instead of
python-magic, which needed the system's libmagic (user, 2026-12-18). Timed jobs: cron-job.org calls the cron route
(user, 2026-12-18).

**Decided (user, 2026-12-12): A, AWS Mumbai (ap-south-1).** ECS Fargate for the API, the workers and the video
worker (plus the video encoder in its own isolated task); RDS PostgreSQL 16, ElastiCache Redis, S3 + CloudFront,
Secrets Manager, ALB + ACM; written in OpenTofu/Terraform (`infra/`). Built locally in phase 11; the live staging
deploy waits for the user's AWS account, domain and GitHub repo (`docs/DEPLOY.md`, pending.md "Phase 11").

**Notes (user, 2026-12-12, phase 11 review fix round 1):**
- **One AWS account for staging and prod, locked down** (docs/DEPLOY.md "How a release is fenced"): the GitHub
  `staging` environment deploys from `main` only (environment rule + workflow guard); one set of ECR
  repositories, and production deploys by digest only the digests the commit's main-branch push run recorded
  when it built them (its `image-digests` artifact), and only if the immutable tag `staged-<sha>` points at
  exactly those (fix round 2: either role can write any tag, so tags are checked against the record; the
  real gates on production are the required reviewer with "prevent self-review" and a ruleset letting only
  maintainers create `v*` tags); GitHub's build-provenance attestations were not used because they need GitHub Enterprise
  Cloud for a private repo. Each deploy role registers task definitions only tagged with its environment, passes
  only its own roles and is denied the other environment's families. `infra/deploy.sh` registers from the
  template revisions OpenTofu wrote (listed in SSM), never "the latest revision", and pins the backup schedule
  to the revision it registered.
- **Encoder S3 locked to our buckets:** the S3 gateway endpoint's policy allows our four buckets and ECR's layer
  bucket (`prod-ap-south-1-starport-layer-bucket`) only; DNS stays open (accepted, docs/SECURITY.md).
- **A restore signs everyone out:** `scripts/after_restore.py` (the restore runbook's step 3) clears every refresh
  token in the restored copy and gives each staff account its live role (or prints the staff list to check
  against the audit log when there is no live database); both go in the incident record.
- **After a restore every account follows the live database (user, 2026-12-12, fix round 2):** when the live
  database can be read, every account in the restored copy (not only staff) takes its `email`,
  `password_hash` and `status` from it, so a password changed or an account suspended after the backup stays
  so; staff also take their role from it. Accounts created after the backup aren't added (they aren't in the
  copy). docs/runbooks/restore.md step 3.
- **After a restore phones send their data again (user, 2026-12-16):** instead of taking what the restored account
  lacks for "removed elsewhere". `users.restored_at`, in `GET /v1/me`, tells them (API.md §4.6 item 11). The two
  "save to your account" switches, the health connections and all consents follow the live database. Without one
  (`NO_LIVE_DATABASE=1`) both switches go off for everyone and the saved heart rate and activity are deleted
  (confirmed by the user, 2026-12-16).

Why it matters: cost, how much server work you do yourself, and where health-related data sits. India's DPDP Act
allows transfer abroad except to countries the government blocks, but people will trust "stored in India" more,
and it keeps latency low for Indian users.

| Option | Notes |
|---|---|
| **A. AWS Mumbai — recommended** | ECS Fargate + RDS Postgres 16 + ElastiCache + S3/CloudFront. All managed, backups and point-in-time restore built in. More set-up; set a billing budget alert on day one |
| B. One VM in an India region + managed Postgres | cheapest and simplest; you patch the VM; harder to scale |
| C. GCP / Azure / DigitalOcean India regions | similar to A; check every piece is offered in that region first |

## D-2. AI provider, model and limits — **account**

**Decided (user, 2026-12-11):** Groq through LangChain (`langchain-groq`, `ChatGroq`), behind `app/clients/ai.py` so it can change. Model name from env `AI_MODEL`, key `AI_API_KEY` (server env only). Limits: 30 messages per Premium user per day, answers up to 800 tokens, monthly budget cap ₹5,000; all three are config keys editable in the admin. Built and tested with `FakeAI`; the one live streamed answer waits for the user's key. Built 2026-12-11: the limits are one admin-editable config key `coach` (with the token prices that price each answer: **placeholders, the user sets them**); model suggestion `openai/gpt-oss-120b` in `.env.example` (Groq lists `llama-3.3-70b-versatile` as deprecated).

Why: cost per message, answer quality in English and Hindi, and what data leaves the server (only the message and
a small context, ARCHITECTURE §16).

- Options: any major hosted LLM API (pick by Hindi quality, price, a data-processing agreement that says prompts
  aren't used for training, and an India or nearby region if offered).
- Limits to set: messages per Premium user per day (proposal 30), max answer length (proposal 800 tokens), monthly
  budget cap (your number; at the cap the coach says it's unavailable until next month).
- **Recommendation:** choose one provider now, keep it behind `app/clients/ai.py` so it can change; start with a
  low cap on staging; legal review of the coach's safety text in Hindi first (pending.md "Content & copy").

## D-3. Push notifications — **account if B**

**Decided (user, 2026-12-11): A.** Keep local notifications on the phone; the server only stores preferences (`notification_preferences`). No push tokens, no FCM. Accepted: reminders stop if the app isn't opened for 14 days.

Today all six notification types are scheduled on the phone and already work offline (PLAN.md milestone 6).

| Option | Notes |
|---|---|
| **A. Keep local notifications; server only stores preferences — recommended for launch** | no new accounts, no tokens, no health-data risk in payloads |
| B. Add server push via Firebase Cloud Messaging (FCM sends to Android and, with an APNs key, to iOS) | needs a Firebase project + Apple APNs key; only useful for things the phone can't know (e.g. a message from support). FCM is only the delivery pipe, not the backend, so it doesn't break the "no Firebase" rule |
| C. Direct APNs + FCM without Firebase SDK on iOS | more work, no real gain |

Also open from pending.md: notifications stop if the app isn't opened for 14 days. Server push (B) would fix that;
otherwise accept it.

## D-4. Payments — **account**

Spec §26: "platform-compliant billing", "do not simulate successful payments".

**Decided (user, 2026-12-11): A.** Google Play Billing + Apple in-app purchase. Built and tested against fake store clients; the sandbox purchase + restore on each store waits for the user's Play Console and App Store Connect accounts, products and keys.
Also decided 2026-12-11 (security review): on the live server, store **sandbox** purchases give Premium only to accounts on an admin-editable allow-list (App Review demo account, own testers); TestFlight and internal-track builds point at staging. Each purchase is **tied to its account**: the phone sets Apple `appAccountToken` / Google `obfuscatedExternalAccountId` to the user id and the server refuses a proof stamped for another account (409); other lock-outs go to support by hand for now.

| Option | Notes |
|---|---|
| **A. Google Play Billing + Apple in-app purchase — recommended** | the stores' rules for digital subscriptions inside apps; server verifies with the store APIs and webhooks (phase 8) |
| B. Razorpay (or another Indian gateway) | not allowed for in-app digital subscriptions on iOS; on Android only under Google's alternative/user-choice billing programme with extra paperwork. Could be used later for a web sign-up only |

Also needed: real prices (today's ₹299 / ₹2,499 are example prices in `subscription.json`), product ids in both
stores, a Google Play developer account and an Apple Developer Program membership.

## D-5. Email provider (sign-up codes, password reset, "your export is ready") — **account**

| Option | Notes |
|---|---|
| **Amazon SES (Mumbai) — recommended if D-1 = AWS** | cheap, same account and region |
| Resend / Postmark / SendGrid | easy set-up, good deliverability, data mostly outside India |

**SMTP, provider-neutral, decided 2026-12-10; provider and copy still open.** The worker sends over SMTP
(`aiosmtplib`, ARCHITECTURE §10.1), so any of the options above plugs in with `SMTP_*` settings and no code
change. Still open: which provider (and its account), and the final email copy (the English copy in
`app/clients/email.py` is interim). Dev keeps the console client; staging and prod refuse it. Any choice needs a sending domain with SPF, DKIM and DMARC records (your DNS). OTP by SMS is **not** proposed
(the prototype uses email codes); say if you want phone-number sign-in.

## D-6. Password reset: code or link?

The prototype shows a "reset link" (demo.json `reset_link_label`). A link needs a web page or app deep link on a
domain you own; a 6-digit code reuses the sign-up code screen.
**Recommendation:** code (same screen and rules as the sign-up code). Switch to links later if you add a website.
**Default taken in Phase 1 (2026-12-10):** code, with the same rules as the sign-up code (ARCHITECTURE §6.1
"OTP codes"). Change it if you prefer links.

## D-7. Google and Apple sign-in — **account**

The Welcome screen has both buttons. Needs a Google Cloud OAuth client (Android + iOS ids) and Apple "Sign in with
Apple" set-up. Apple requires Sign in with Apple in the iOS app if Google sign-in is offered there.
**Recommendation:** build email sign-in first (phase 1), add Google/Apple as phase 1b as soon as the accounts exist;
if they aren't ready by launch, hide the buttons instead of showing mocks.
**Google built 2026-12-18 (user: "also add login with google")**, Android only, run by the server
(no Google SDK or Android client id in the app); the button shows once the server's three GOOGLE_* settings are set. Apple, and Google on iPhone, stay open.

## D-8. Activity data on the server: how much? — needed by phase 4b (**decided 2026-12-10: option A**)

Activity spec §10.12: "minimise retention and avoid uploading raw records unless necessary". Also, today
sync_privacy.json keeps health connections **on the phone only**.

| Option | Notes |
|---|---|
| **A. Daily totals + sessions only, and only after an explicit "Save activity to your account" switch (off by default, like heart rate) — recommended** | smallest footprint; enough for the Activity tab on a second phone and for coach context |
| B. Every record the phone reads | most detail; most sensitive; more storage |
| C. Nothing on the server (Activity tab phone-only) | simplest; nothing survives a lost phone; the coach can't use activity |

The privacy pages and `sync_privacy.json` storage groups will need a content update for A or B.
**Decided 2026-12-10 (user): option A.** The server keeps only daily totals and sessions, never raw records, and
only after the person turns on **"Save activity to your account"** (`activity_to_account`, off by default, like
D-16): while it is off, activity writes get 422 `activity_sync_off`; on records a `user_consents` row of kind
`activity` (notice version, time); off withdraws it and deletes every day total, session and connection, goals
kept, in the switch's own transaction. The server records what the person allowed
(`connected_health_sources.granted_types`) and rejects any row of another type. **Retention:** until the person
or the account deletes it (same as workouts). Built in phase 4b; the three tables option A doesn't need
(`activity_records`, `health_sync_logs`, `health_sync_cursors`) and the `aggregate_activity_daily` job were
dropped (DATA_MODEL §7). Heart rate and resting heart rate are not part of activity on the server (they stay
under D-16). Content follow-ups: the switch's wording and notice version, the new data type ids in
wearables.json, and the `sync_privacy.json` storage groups (activity in "account" while the switch is on).

## D-9. Retention periods

Proposals (DATA_MODEL.md §16); a lawyer should confirm:

| Item | Proposal |
|---|---|
| Database backups (point-in-time) | 14 days; weekly dumps 30 days |
| Deleted-object versions in storage | 30 days |
| App/access logs | 30 days searchable; 1 year archived only if the DPDP Rules require it for your size |
| Audit log (staff actions) | 2 years |
| Store webhook events | 2 years |
| Health sync logs | not stored (D-8 option A keeps no sync logs) |
| Inactive accounts | no auto-delete (alternative: delete after 3 years inactive with an email warning) |
| How long the **phone** keeps its copy after upload (pending.md open question) | keep it (the phone is the main copy; the app's own history needs it) |

**Decided (user, 2026-12-12): the proposals.** Backups 14 days, weekly dumps 30 days, deleted storage versions 30
days, app logs 30 days, staff audit log 2 years, store webhook events 2 years. **Inactive accounts are never
deleted automatically.** Where the server enforces a period it is the admin-editable `retention` setting with a
seeded default and a range (DATA_MODEL §14, docs/CONFIGURATION.md): audit log 24 months (the database refuses to
delete a younger row whatever the setting, migration `0017`), store events 24 months, export files 24 h and rows 30
days, staging uploads 24 h, ended sign-ins 7 days, expired codes 1 day. Backups, storage versions and logs are the
host's settings (phase 11). Built in phase 10 (`purge_expired`, nightly). A lawyer should still confirm the
periods.

**Logs (user, 2026-12-12, phase 10 fix round 1):** app and access logs are **searchable for 30 days**, then kept
**archive-only for 1 year** (not searchable, read only for an incident or a legal request), then deleted. This is
the log host's setting: phase 11 infrastructure (pending.md Phase 11).

## D-10. Two phones on one account

The sync rule is "last edit on this phone wins" (sync_privacy.json `conflict`). With two phones, the last upload
wins and the other phone doesn't learn about it until it downloads history.
**Recommendation:** accept last-write-wins for v1 (people rarely edit one workout on two phones); add a "download my
history" pull on sign-in (uses `GET /v1/workouts`). Revisit only if users complain.

## D-11. DPDP notice and grievance contact

Needed: the name/email of the person who answers privacy requests (shown in the app), the privacy notice text and
its version number, and a breach-response contact. The app's privacy policy screen is a placeholder today
(pending.md #18). **Recommendation:** a dedicated mailbox (e.g. privacy@your-domain); legal text before launch.

**Decided (user, 2026-12-12):** an admin-editable setting `grievance_contact` holding the officer's name, email,
the privacy-notice version and a breach-response contact. It ships empty and `/v1/meta/app-config` shows it as
not set (`null`); **production refuses to start while it is empty** (dev and test start). Set it before the first
production start with `python -m app.seed --set grievance_contact '{…}'`, then in the admin. The phone sees the
name, email and notice version, never the breach contact. Built in phase 10. Still open: the names and addresses
themselves, the notice text, and legal review of docs/runbooks/breach.md (a draft).

**Decided (user, 2026-12-12, phase 10 fix round 1):**
- **Staff notes** on a deleted person's reports are erased with what they wrote: the purge sets `note` to NULL
  along with `description` (ARCHITECTURE §18).
- **Account deletion sends a notice email**, "Your workoutIQ account was deleted", when the account closes (the
  person's own `DELETE /v1/me` and the admin's `users.delete`), to the address the account had. It holds no data
  of the person's: only where to write if it wasn't them (the grievance contact's email; a generic line while
  that is unset in dev). Template `account_deleted` (html + txt + preview), interim copy for content-curator.
- **`DELETE /v1/me/coach-chats`** is built: owner-only, 204, idempotent, erases every coach conversation and
  message of the person (API.md §16).
- **The server's export has its own format**, `workoutiq-server-export`, with every group's record shape in
  API.md §16; it is not reshaped to the phone's `workoutiq-export` file.

## D-12. Local object storage for development

The brief asks for MinIO. As far as I know, MinIO's free community edition moved to a source-only / maintenance
model in late 2025, so new Docker images may not be published. It's only used on your machine and in CI.
**Recommendation:** pin the last MinIO image tag that works at setup time; if it isn't available, use SeaweedFS or
Garage (both S3-compatible) — the app only uses the S3 API, so nothing else changes. Production uses the host's
storage (D-1).

**Checked 2026-12-10 (Phase 0):** `minio/minio` is gone from Docker Hub ("object not found"); quay.io needs a login.
`chrislusf/seaweedfs` is current (about 100 MB). Storage is left out of Phase 0 because nothing uses it yet; pick
the local store in the first phase that stores files (5, photo upload).

**Decided (user, 2026-12-10): no Docker for local dev for now.** The backend uses the Postgres 16 and Redis already
running natively on this machine (Postgres 5432, databases `workoutiq` / `workoutiq_test`; Redis 6379, DB 1 for dev
and DB 2 for tests). `make up` / `make down` only print a note; `docker/docker-compose.yml` and `docker/Dockerfile`
are kept for later (CI, staging, D-1).

**Decided (user, 2026-12-10, phase 5):** local storage is the native MinIO binary (`/usr/local/bin/minio`,
RELEASE.2025-09-07) on a free localhost port, data in a scratch folder (`make minio`, README "Photo storage").
The app talks only the S3 API through `aioboto3`; production is AWS S3 in Mumbai (`ap-south-1`) later (D-1).
Credentials are placeholders in `.env.example` only.

## D-13. Error tracker

**Changed (user, 2026-12-18): no Sentry, no SENTRY_DSN.** `sentry-sdk` and `app/clients/error_tracker.py` are removed;
errors are only in the logs (FastAPI Cloud's log view). The text below is the earlier decision.

**Decided (user, 2026-12-12): Sentry on staging and prod**, with the official `sentry-sdk` (3.1) and its FastAPI
and arq integrations, off when `SENTRY_DSN` is unset (dev, test); staging and prod refuse to start without it.
Request bodies, headers, cookies, query strings, emails, users, log lines, job arguments and local variables are
never collected and are dropped again before sending (`app/clients/error_tracker.py`); no health data leaves.

Options: none (logs only), Sentry (hosted, has a free tier), self-hosted GlitchTip. If used, request bodies,
headers and user emails are scrubbed before sending (no health data leaves).
**Recommendation:** Sentry on staging and prod with scrubbing on; decide at phase 11.

## D-14. Upload limits (admin, photos)

Today's admin limits are "prototype choices" (admin_demo.json `upload_limits`): images ≤5 MB, ≥600 px; video ≤100 MB,
≤60 s; GLB ≤50 MB. The 50 MB GLB size is also flagged as too big for a phone download (pending.md "3D / anatomy").
**Recommendation:** keep image/video limits; GLB ≤25 MB after compression; progress photos ≤10 MB in, stored
re-encoded ≤2048 px. Antivirus scanning not needed because every file is re-encoded or parsed (say if you want it).

**Changed (user, 2026-12-20):** images are sent to the API in one request and checked there, not staged in
storage first; photos ≤5 MB in (was 10). Videos stay staged.
**Decided (user, 2026-12-10, phase 5), photos:** ≤10 MB in; Pillow re-encodes in the worker to WebP ≤2048 px with
a 400 px thumbnail (avatar 512 px), all three the `image_sizes` setting and 10 MB the `uploads.photo_max_mb`
setting (the admin may lower them; 2048 px and 10 MB are the ceilings); every EXIF/GPS/XMP/ICC tag dropped; presigned PUT → `complete` → presigned
GET (5 minutes) for the owner only, anyone else gets 404. **One shared upload pipeline** for every upload
(ARCHITECTURE §11a): the real MIME type sniffed from the bytes (`python-magic`, never a name or extension: the
API takes no file name), no hidden content (nothing after the image's end, no script/executable/test-virus markers
in metadata or text chunks), a decompression-bomb limit (40 MP; PNG and WebP 12 MP since 2026-12-20), one frame, `verify()` + `load()`, then the
re-encode. **Malware: Python content checks plus re-encode; no ClamAV (user, 2026-12-10).** Revisit for video and
GLB uploads (phase 9), which can't be re-encoded the same way.

**Decided (user, 2026-12-11, phase 9), admin uploads:** images ≤5 MB and ≥600 px; video ≤100 MB and ≤60 s; GLB ≤25 MB after compression. These are ceilings; each is an admin-editable setting that may only be lowered. **Video:** the worker re-encodes every video with ffmpeg to MP4 (H.264), drops all metadata and keeps only the re-encoded copy (same rule as photos). **GLB:** a strict pure-Python parse: valid header and chunk layout, JSON + BIN chunks only, no external URIs, no unknown/extra chunks or extensions that can carry code, nothing after the declared length; mesh names checked against the anatomy manifest; the file is kept only if every check passes.

**Decided (user, 2026-12-11, phase 9 security review), admin access:** opening one user's page in the admin writes a `user.view` audit row (who viewed whom, when); lists and searches are not logged. The audit log (and the dashboard's recent-activity list) needs a new `audit.view` permission held by **admin and support only**; content editors keep the rest of the dashboard.

**Superseded in part (user, 2026-12-12, D-22):** the server no longer takes 3D models, so the GLB limit
(`uploads.glb_max_mb`), the GLB parse and the GLB notes below no longer apply; the image and video limits and
checks stay as decided.

**Decided (user, 2026-12-11, phase 9 parts 3–4 security review):** anatomy GLBs with embedded texture images are **refused** (models use the app's flat colours). ffmpeg: **harden now** (codec allow-list, no secrets in its environment, videos one at a time on their own queue), and run the encoder in **its own container with no network and no secrets at deploy (Phase 11)**. GLB compression: **Draco and meshopt allowed**; the phone's and admin's 3D viewers must use a maintained decoder. Also (orchestrator, safe default): an upload completed by staff who are later suspended or lose the permission is dropped, not kept; one draft anatomy version per body stays the rule.

**Decided (user, 2026-12-11, phase 9 parts 1–2 round 2), old workouts always sync:** a workout upload (C1, C2) may use any exercise that is published, archived, or one this person has already logged before (any status). Staff can still unpublish freely; a draft nobody logged stays refused. Also (round-2 bug fix, not a user choice): program routine ids stay reserved: a routine removed in the admin (or dropped from the seed files) is archived, never deleted, so its id can't name another routine later.

## D-15. Extra encryption for sensitive fields

The database and storage are encrypted at rest by the host. Extra app-level encryption of fields (workout notes,
heart rate, measurements, coach chats) protects against a database dump leak but makes search and reporting harder
and adds key management.
**Recommendation:** not for v1; rely on host encryption, a private network, least-privilege DB roles and backups
encrypted with a separate key. Revisit if you store more health data (D-8 option B).

## D-16. "Save heart rate to your account" — final decision (**decided 2026-12-10**)

Interim decision 2026-12-08: a per-person switch, off by default (sync_privacy.json `hr_sync`, "final with the
backend"). **Recommendation:** keep it exactly as is. The server refuses heart-rate uploads while the switch is off
(API.md C6/C8).
**Decided 2026-12-10 (user):** keep it. The switch stays **off by default**; the server refuses heart-rate uploads
while it is off (422 `hr_sync_off`); turning it off deletes the server's heart-rate copies (the switch's own
transaction; there are no Redis copies, C6 keeps nothing in Redis). **Retention:** kept until the person or the
account deletes them. Built in phase 4a.
**Defaults kept (user, 2026-12-10):** at most 500 health uploads (C6 + C9) per person in any 24 h (`health_day`,
counted only for valid, allowed uploads), and a device name of at most 248 characters (Bluetooth's limit).
The switch records consent: on appends a `heart_rate` row to `user_consents`, off marks it withdrawn.

## D-17. Catalogue ids: keep the readable ids from the data files?

Spec §22 asks for UUID ids. The data, the phone, the admin and the 3D mesh names all use readable ids
(`flat_bench_press`, `biceps_long_head`).
**Recommendation (DATA_MODEL.md §0):** both — UUID primary keys inside the database (meets §22), and the readable
id stored as `key` and used in the API (meets the shared-ID rule in AGENTS.md). No app change needed.
Alternative: expose UUIDs in the API — every client would need a mapping table; not recommended.
**Default taken in Phase 2 (2026-12-10):** the recommendation. UUID primary keys and foreign keys in the
database; the readable id is `key` (unique, `^[a-z0-9_]+$`) and is the `id` in every API response and path.

## D-18. User reports from the app

The admin has a Reports screen (content errors, bugs, coach answers), but the phone has no "report a problem"
action yet, so reports would only ever be sample data.
**Recommendation:** add `POST /v1/reports` (API.md §18) in phase 9 and a small "Report a problem" action on
exercise detail, food detail and coach answers in the app (ux-designer → flutter-engineer). Or drop the report
types the app can't create.

## D-19. Free vs Premium on the server

Spec §26 lists Premium features ("advanced anatomy", "AI personal coach", "advanced workout plans", "detailed
analytics", "personalised nutrition", "additional training programs") and Free ones ("limited workout plans").
The prototype enforces some of this on the phone (`subscription.json locked_in_prototype`). The server must
enforce the same lines, so they need to be exact:

| Feature | Proposal |
|---|---|
| Coach | Premium only (coach.json `access`) |
| Programs with `access: premium` | body readable by Premium only; names visible to all |
| Custom routines | free: up to 3 (proposal); Premium: unlimited |
| Detailed analytics (`/v1/progress` beyond 4 weeks, strength series) | Premium |
| Meal plans | sample days free; personalised plans Premium (not built yet) |
| Advanced anatomy | phone-side only today; nothing for the server to enforce |

**Defaults taken in Phase 2 (2026-12-10), cheap to change:** premium program bodies need Premium (no token →
401, free plan → 403 `premium_required`; everyone is on the free plan until phase 8), names and cards visible to
all; meal plan sample days are public. The rest of this table waits for the phases that build it.

**Decided (user, 2026-12-10, built in phase 5):** everyone is on the free plan until phase 8; the plan check is
one small function (`services/users.py` `plan_of` / `require_premium`). Free: **3 custom routines** (a 4th → 403
`premium_required`; replacing an existing one always works); **progress: the last 4 weeks** (`range=week|month`);
`range=year` or `strength=true` → 403 `premium_required`. Meal plan sample days stay public; personalised plans
are not built. Both are the `plans` configuration key (`free_routines` 3, `free_progress_ranges` `["week",
"month"]`; user rule 2026-12-10: product settings live in the table, docs/CONFIGURATION.md), so the admin can
change them; `plans` is public in `/v1/meta/app-config` so the phone gates the same ranges.

**Free users keep their whole history (user decision 2026-12-10):** measurements, the weight log, progress
photos and personal records are never cut to 4 weeks on the free plan. Only `/v1/progress` analytics beyond the
free ranges (and `strength=true`) are Premium.

**Since 2026-12-16 these limits apply only while `plans.limits_enabled` is on; it is off (D-24).**

## D-20. Where the code lives, and GitHub — **account**

**Changed (user, 2026-12-18):** the backend keeps its own copy of the seed files in `seed_data/` (`make seed-sync`
copies them from `fitzone-design/data`, which stays the source). The images build from the backend alone. CI still
checks out `fitzone-design` for the cross-project contract tests and the copy check.

**Decided (user, 2026-12-12): A.** `workoutiq-backend` becomes its own private GitHub repo; CI checks out
`fitzone-design` at the commit in `fitzone-design.ref` (read-only deploy key) for the seed data. The user creates
both repos and pushes; Claude runs no git or GitHub commands. (Before: 2026-12-10, local folder only.)

This folder (`workout/`) is not a git repo; `fitzone-design/` has its own. The backend needs a repo for CI
(GitHub Actions), and CI needs the seed data from `fitzone-design/data`.

| Option | Notes |
|---|---|
| **A. `workoutiq-backend` as its own private GitHub repo; CI checks out `fitzone-design` at a pinned commit — recommended** | clean history; data stays in one place (not forked) |
| B. One monorepo for mobile, admin, backend, design | simplest cross-checks; a bigger change to how you work today |
| C. Git submodule of `fitzone-design` inside the backend repo | pins data exactly; submodules are fiddly |

Also: AGENTS.md says `backend/`; the plan uses `workoutiq-backend/` to match the other apps. Update AGENTS.md
(and the backend-engineer agent's write paths) when you approve.

## D-21. A sign-up squatted on someone else's email

**Decided (user, 2026-12-10): option A, generalised — the password is set on the code screen.** Register only
checks the password; `verify-email` takes `{email, code, password}` and sets it. An unverified account has no
password, so login answers like a wrong password and sends nothing. Reviewers had reproduced three takeover
paths with the earlier "password tied to code" design (login resend after expiry, burning the owner's code then
signing up again, and a squat kept alive by signing in); none works when the inbox holder types the password.
Phone change: the code screen sends the password (flutter brief, phase 1 report).

## D-22. The 3D body ships with the apps; body data comes from one snapshot (**decided 2026-12-12**)

**Decided (user, 2026-12-12):**
- **The 3D body ships inside the phone app and the admin, never from the server.** The server has no 3D model:
  no model versions, manifests, mesh mapping or GLB uploads. Migration `0021_remove_anatomy_models` drops
  `anatomy_bodies`, `anatomy_models`, `anatomy_meshes`, `anatomy_model_structures`, `anatomy_no_mesh_decisions`,
  the `anatomy_glb` upload purpose, `media_files.anatomy_model_id` and `uploads.glb_max_mb` (a saved value loses
  that field and keeps the rest). `GET /v1/anatomy/*`, `/v1/admin/anatomy/*` and `mesh_names`/`meshes` in the muscle
  answers are gone. Muscle ids stay the shared contract with the apps' mesh names.
- **Body data stays on the server** (muscles, muscle groups, exercises, the exercise↔muscle mapping, equipment,
  workout categories), and the phone fetches it through **one snapshot endpoint**, `GET /v1/catalog`
  (API.md §6): each list is the phone's bundled seed file of the same name; ETag / 304; cached per catalogue
  version.
- The phone will use `dio` for it; the admin switches only its body-data screens to the server. Both are later
  tasks (pending.md).

**Decided (user, 2026-12-12, fix round 1): keep the files' hand-picked order.** `position int4 NOT NULL` on
`anatomical_muscles`, `exercises`, `equipment`, `workout_categories` and `exercise_muscles` (migration `0022`,
backfilled from the seed files where the rows exist, else in the old sort). The seed writes each row's file
index (like `muscle_groups.sort_order`, `muscle_related.position`, `exercise_equipment.position`); rows made in
the admin get max + 1 (a saved mapping keeps the order the admin sent, reusing the exercise's own positions:
fix round 2, DATA_MODEL §2). The snapshot and the public lists with
no other sort order by `position`; the contract test compares the snapshot with the files in order.
Also (user, same round): `0021` is accepted as a one-time exception to expand → migrate → contract, because no
environment had ever been deployed; rolling back across it = `alembic downgrade 0020` first (DEPLOY.md).

---

## D-23. One starting migration (**decided 2026-12-16**)

User: remove all migration files, empty the local database and generate the migration again. The 27 files
`0000`–`0026` became one, `0001_initial_schema.py`; a schema dump of both was compared and is the same. Possible
because no environment had been deployed. Their data steps and tests went with them. The next migration is `0002`,
and from the first deploy on an old migration is never edited or removed.

**Again on 2026-12-23** (user: "remove all migration and create one"; the user deletes all data on the live
database). `0002`–`0008` were folded into `0001_initial_schema.py`; a schema-only `pg_dump` of the old chain and of
the new file is the same. `0007`'s data step (cut old admin sign-ins to 12 h) and its test went. The live database
must be empty before `alembic upgrade head` runs (DEPLOY.md). The next migration is again `0002`.

---

## D-24. Plan limits are off until Premium can be bought (**decided 2026-12-16**)

User: the phone app drops its Premium and AI coach screens until real payments exist. Nobody can buy Premium then,
so the server must not refuse free accounts what they can't unlock.

- One setting, `limits_enabled` in the existing `plans` configuration key, **default `false`**. No migration: a row
  saved without it reads as `false`.
- **Off:** premium programs (body and active program), custom routines, and every progress range and the strength
  series are open to everyone; a premium program's body also without a sign-in, like a free one. Programs keep
  their `access: premium` mark and `Me.plan` still says `free`.
- **On:** exactly D-19.
- **The AI coach stays Premium-only in both cases** (it costs money, and no app screen uses it).
- Off, a person can keep at most 200 custom routines (`MAX_ROUTINES`, a code bound against abuse; the number is a
  proposal): one more → 422, not `premium_required`.
- A premium body is always `Cache-Control: private`, so no shared cache still serves it after the limits go on.
- Switching on later takes nothing away: routines over the free count and an active premium program stay; only new
  ones are refused. The phone needs its upgrade screen back first.

## D-25. No staff idle sign-out (**decided 2026-12-25**)

User: "remove this" (the "signed out after 30 minutes without activity" message). 2026-12-25 user removed the staff
idle sign-out; 12 h limit kept. The API no longer ends an admin sign-in that hasn't refreshed for 45 minutes
(`ADMIN_IDLE_MINUTES` is gone); the 12 h end from login, refresh-token rotation with reuse detection, and the
password-change liveness check stay.

---

## Smaller points (answer any time)

- **Demo email:** `demo@workoutiq.app` may be a real domain (pending.md). The dev seed uses `demo@example.com`.
- **`sync_privacy.json` wording:** `idempotency.server_id` says edits are "PATCHed"; the engine and the server use
  PUT. Content-curator should update the text.
- **Account deletion with an active store subscription:** we can't cancel it for the person; the app must tell them
  to cancel in Google Play / App Store (store policy). OK?
- **Popular exercises** (spec §10): computed from everyone's logged workouts (counts only, no personal data). OK to
  use aggregated workout counts this way? The privacy notice should say so.
