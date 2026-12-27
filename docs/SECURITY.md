# Security pass: OWASP API Security Top 10 (2023)

Phase 11 walk-through (BUILD_PLAN phase 11 item 3, ARCHITECTURE §17), 2026-12-12. Each risk has the control and
the test that proves it, or a note where a test can't. Re-run this list before each launch and when a phase adds
endpoints.

| Risk | Control | Proof |
|---|---|---|
| **API1 Broken object-level authorisation** | Every private repository query filters by the caller's `user_id`; another person's id answers 404, never 403 (no existence hint). Sync writes for an id owned by someone else never touch it. | `tests/integration/test_workouts.py::test_another_persons_workout_is_not_found_and_never_touched`, `test_heart_rate.py::test_another_person_never_sees_or_touches_your_heart_rate`, `test_imports.py::test_another_persons_merge_never_reaches_your_workout`, the contract tests' 404 rows; purchases tied to another account are 409 (`test_subscriptions.py`) |
| **API2 Broken authentication** | Argon2id; 15-minute access JWTs with `iss`/`aud`/`kid`; refresh rotation with reuse detection; one device at a time; sign-in pauses per IP + email; no account-exists hints (one 401, one `code_invalid`); OTP codes HMAC'd with a pepper; admin uses `__Host-` cookies + CSRF | `tests/integration/test_auth*.py`, `test_single_session.py`, `test_auth_limits.py`, `tests/unit/test_security.py` |
| **API3 Broken object property-level authorisation** | Phone request schemas never take `user_id`, `role`, `plan` or `status`: the owner always comes from the token, and unknown fields are ignored. The admin's requests that change an account's status or a report's status are their own routes, each behind `require_perm` and written to the audit log, and their bodies refuse unknown fields (422). Response schemas list their fields (nothing else is serialised); the export is its own whitelist format | `test_workouts.py::test_unknown_fields_are_ignored`, `tests/integration/test_route_permissions.py`, `tests/contract/test_privacy_contract.py`, the OpenAPI drift tests (`tests/contract/test_docs_drift.py`) |
| **API4 Unrestricted resource consumption** | Per-user and per-IP rate limits (ARCHITECTURE §9); 1 MB JSON bodies, 5 MB sync batches (413); page-size caps; coach daily quota and monthly budget; upload size in the presigned PUT; decompression-bomb and pixel caps; ffmpeg under `prlimit` in its own container, which turns a second request away (503) instead of buffering it, and whose answer the worker reads capped and checks (MP4 by its bytes, sizes and length within bounds); X-Forwarded-For trusted only from the load balancer (staging and prod refuse `FORWARDED_ALLOW_IPS=*`, which would let a client pick its own IP) | `test_rate_limit.py`, `test_workouts.py::test_a_body_over_5_mb_is_413`, `test_coach.py`, `tests/unit/test_file_checks.py`, `test_video.py`, `tests/unit/test_video_encoder.py`, `tests/test_config.py::test_trusting_every_proxy_is_refused_online` |
| **API5 Broken function-level authorisation** | `require_perm(area, action)` on every admin route from the `admin_demo.json` matrix; a test walks all routes | `tests/integration/test_route_permissions.py`, `tests/admin/test_role_matrix.py` |
| **API6 Unrestricted access to sensitive business flows** | Premium comes only from the store's server answer (never the phone's word); sign-up, reset and export are rate-limited; 3 exports a day | `test_subscriptions.py` (forged and repeated webhooks, sandbox rules), `test_export.py` |
| **API7 Server-side request forgery** | The server never fetches a URL a client sent. Uploads go to keys the server chose (presigned); outbound calls go only to fixed hosts (stores, Google certs, AI provider, SMTP). | Note: by design. No request schema has a URL field (`UploadRequest` is `{content_type, size}` only; `docs/openapi.json`) |
| **API8 Security misconfiguration** | Security headers (HSTS, nosniff, frame DENY, CSP `default-src 'none'`, `no-store`) on every answer; `/docs`, `/redoc`, `/openapi.json` only in dev; CORS only for the admin origin; only the API domain is answered (the ALB forwards only `Host: <api_domain>`, anything else gets its fixed 404; the app answers a Host outside `ALLOWED_HOSTS` with 400, except `/healthz` and `/readyz` for the ALB's IP-host health check; staging and prod refuse `*` or local names there); TRACE refused; non-root, read-only-where-possible containers with all capabilities dropped; staging and prod refuse placeholder secrets, a missing video encoder (worker mode), console email, plain-text SMTP, debug logs, a non-`https://` admin origin; database connections check the server's certificate and name (`verify-full`, RDS CA bundle in the image) | `tests/integration/test_security_pass.py` (incl. `test_a_request_for_another_host_is_400`), `tests/test_health.py::test_health_checks_answer_the_load_balancers_ip_host`, `tests/unit/test_errors.py::test_security_headers`, `tests/test_config.py` (`test_a_placeholder_secret_is_refused_online` covers every secret setting; `test_every_secret_setting_is_in_the_placeholder_list` fails when a new one is added without it) |
| **API9 Improper inventory management** | One OpenAPI file, generated (`make openapi`) and committed to `docs/openapi.json`; CI fails when it is out of date; API.md checked against the routes; one version prefix `/api/v1`; staging and prod are the only deployed environments | CI step "docs/openapi.json is up to date", `tests/contract/test_docs_drift.py` |
| **API10 Unsafe consumption of APIs** | Store webhooks verified (Google OIDC token, Apple signed JWS chain) and treated only as "look again"; AI answers streamed through the coach guard; outside clients behind `app/clients/` with timeouts | `test_subscriptions.py` webhook tests, `tests/unit/test_coach_guard.py`, `tests/unit/test_store_clients.py` |

## Also checked in phase 11

- **Fuzzing:** Schemathesis (dev dependency) against a local server: `uv run schemathesis run
  http://127.0.0.1:8000/openapi.json --checks all -H "Authorization: Bearer <token>"`. The result of the phase 11
  run is in the BUILD_PLAN phase 11 status. On staging the schema isn't served: run it from the committed
  `docs/openapi.json` with `--url https://<staging host>`, with a staging test account only.
- **Dependencies:** `pip-audit` on the locked dependencies and a gitleaks secret scan run in CI on every push.
- **Database rights:** the API and workers connect as `workoutiq_app`, which owns nothing: it can't disable the
  audit log's triggers, TRUNCATE, change rows of `audit_logs` or `alembic_version`, or create objects. On
  Supabase, `python -m scripts.db_roles supabase` makes it (README "Least-privilege database login"). Every
  table has row-level security with no policies (migration `0008`), which shuts out Supabase's `anon` and
  `authenticated` roles; `workoutiq_app` and `workoutiq_backup` have BYPASSRLS (`tests/integration/test_rls.py`,
  `test_db_roles.py`). The weekly
  dump connects as `workoutiq_backup` (`pg_read_all_data`), which can change nothing and can't create
  temporary tables (TEMPORARY is revoked from PUBLIC; none of our roles uses them); its password comes from
  the environment, never a command line (`scripts/db_roles.py`, `tests/integration/test_db_roles.py`). Each dump
  is read back in full (`pg_restore --file=/dev/null`) before it moves from `incoming/` to `weekly/`, and a
  week without a saved dump alarms.
- **Error reports:** none: no error tracker since 2026-12-18 (user); exceptions go to the logs, which hold no tokens, passwords, emails, health values or bodies.
  the path itself); bodies, headers, cookies, query strings, users, log lines, job arguments and local variables
  are never collected, and `scrubbed` keeps only an allow-list of event fields, so one a new SDK adds is dropped
  too (`tests/integration/test_error_tracker.py`).
- **Video decoding:** ffprobe and ffmpeg run in the encoder container: no secrets, no AWS role, read-only root
  file system, reachable only from the video worker's security group. Its subnets have no route to the
  internet: only the ECR and logs endpoints, and S3 through a gateway endpoint whose policy allows our own
  buckets and ECR's image layers only (infra/modules/workoutiq/network.tf, ecs.tf,
  `tests/unit/test_video_encoder.py`). The worker checks the encoder's answer like an upload: an MP4 by its
  bytes, its top-level boxes walked to the exact end (no trailing data), sizes and length within bounds.
- **Releases (one AWS account, user decision 2026-12-12):** only `main` deploys staging, after CI; production
  deploys by digest only the digests the commit's main-branch push run recorded when it built them, and only if
  `staged-<sha>` points at exactly those (a forged `<sha>`, `staged-<sha>` or `release-<sha>` tag stops the
  release; it is never deployed); the real gates on production are the required reviewer (prevent
  self-review) and a tag ruleset letting only maintainers create `v*`; each deploy role is fenced to its own
  environment; every action pinned to a commit SHA, every image (BuildKit's too) to a digest, and uv and
  pip-audit to versions, enforced by `scripts/check_pins.py` (docs/DEPLOY.md "How a release is fenced",
  "Pins"; infra script checks run against stub `aws`/`gh`/`docker` in phase 11 fix round 2).
- **Restores:** a restore signs everyone out, gives every account its live email, password hash and status and
  staff their live role before traffic resumes (user decision 2026-12-12). The heart-rate and activity switches
  follow live too, with health connections and consents, and what they had deleted is deleted again; without a live
  database (which must be said explicitly) both switches go off for everyone
  (`scripts/after_restore.py`,
  docs/runbooks/restore.md, `tests/integration/test_after_restore.py`, the restore drill).

- **3D model removed (user decision 2026-12-12, DECISIONS D-22):** the server takes and parses no 3D files any
  more (the GLB parser, the `anatomy_glb` upload purpose and the admin model routes are gone), so that upload
  surface is closed. The public body-data snapshot `GET /v1/catalog` (about 145 KB)
  is rate-limited like every catalogue read (300 a minute per IP), answered from the Redis cache per catalogue
  version (a miss runs 11 small queries), and holds only published content.

## Known gaps (accepted or open)

- Private photos are served by presigned S3 links: S3 can't add `X-Content-Type-Options: nosniff` to them. The
  files are re-encoded WebP stored with a fixed Content-Type, so a browser has nothing else to sniff.
- No WAF in front of the load balancer (rate limits are in the app). Add AWS WAF's managed rules if abuse shows.
- Field-level encryption is open (DECISIONS D-15); storage and database encryption at rest are on.
- The encoder's subnets still resolve DNS (the VPC's resolver), a slow side channel for a decoder exploit; the
  encoder holds no secret or role to leak through it.
- The OpenTofu state holds the generated secrets (the state bucket is TLS-only and admin-only); OpenTofu 1.11's
  write-only arguments would keep them out (pending.md).
- `ecs:RegisterTaskDefinition` may not be scoped by family in IAM; the deploy roles' other fences hold either
  way (docs/DEPLOY.md, check with the policy simulator after the first apply).
- Both deploy roles can write any image tag name (ECR has no condition key for it): the scripts check every tag
  against the recorded digests, and the production job runs the tagged commit's own workflow, so the gates are
  the reviewer and the `v*` tag ruleset (docs/DEPLOY.md "How a release is fenced").
- The staging role can start staging tasks in production's subnets with production's security groups (network
  reach to the prod database and Redis ports) but with staging roles only, so without any production
  credential. No ECS condition key for subnets or security groups could be confirmed offline (pending.md).
- `workoutiq_backup` can still create large objects (`lo_create`, `lo_from_bytea`): those functions belong to
  the RDS superuser, so EXECUTE can't be revoked from PUBLIC there. Worst case is storage use by whoever holds
  the backup password, which lives only in the backup task's secret.
