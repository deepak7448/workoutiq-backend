# Staff session changes: backend review (2026-12-23)

> **2026-12-25:** the user removed the staff idle sign-out (the 45 min idle limit, `ADMIN_IDLE_MINUTES`); the 12 h
> limit is kept. The idle findings below are history.

Reviewer: backend-reviewer (read-only). Scope: the 12 h end for admin sign-ins, the 45 min idle limit on refresh,
password change keeping the client, and bounds on the token-lifetime settings.
Files: `app/core/config.py`, `app/repositories/tokens.py`, `app/services/auth.py`, `app/api/v1/auth.py`, `.env.example`,
`tests/integration/test_single_session.py`, `tests/test_config.py`, `docs/API.md`, `docs/ARCHITECTURE.md` §6,
`docs/CONFIGURATION.md`, `docs/DATA_MODEL.md`.

## Verdict: FAIL (changes requested)

There are no blockers. The main requirements work: the 12 h end, rotation not extending it, the idle refusal that
ends the sign-in, the phone being unaffected, and the bounds. One requirement is broken by a race (S1), and the
guard behind it has no test (S3).

## Checks run (real output)

- `python3 -I ../.claude/skills/fitzone-backend/scripts/check_layers.py app` → `check_layers: OK (189 files)`
- `uv run ruff check . && uv run ruff format --check .` → `All checks passed!` / `330 files already formatted`
- `uv run mypy app tests scripts` → `Success: no issues found in 307 source files`
- `pytest tests/integration/test_single_session.py tests/test_config.py tests/integration/test_auth_admin.py` → `172 passed in 19.56s`
- Full suite (`pytest --cov=app`): `2524 passed, 18 skipped, 9 xfailed in 2097.77s`, 98 % (details at the end).
- Reviewer repros: `test_rev_staff.py`, run against the repo code with nothing edited (scratchpad; method below):
  R1 logout during password change → `change: 200 row revoked_at: None client: admin` (FAILED, i.e. reproduced);
  R2 password change on an admin sign-in already ended → `401 unauthenticated` (OK);
  R3 password change on a phone sign-in already ended → `200`, row live again (reproduced);
  R4 refresh at exactly 45:00 idle → `401 token_expired`.
- Mutation: replaced `AuthService.staff_session_end` with a version that has no liveness checks (monkeypatch plugin)
  → every test that touches password change still passes: `116 passed` (integration/admin) + `26 passed`
  (`tests/contract/test_error_bodies.py`).

What was checked and found right:
- `rotate` is still one UPDATE. The idle clause `client != 'admin' OR last_used_at > now - idle` sits in the same
  WHERE as the rest, so it can't race a parallel refresh. The 15 s grace path is also refused once idle, and the
  first refresh of a pair moves `last_used_at`, so the second (grace) one isn't refused as idle.
- `rotate` and `refuse_refresh` use the same cut-off (`>` and `<=` against one `admin_used_since`). The
  classification can't drift between them.
- Two parallel refreshes on an idle sign-in: both 401 (`token_expired`, then `unauthenticated`), and the family is
  revoked once.
- Times: everything is timestamptz, and `datetime.now(UTC)` is used throughout. `last_used_at` is NOT NULL, so rows
  from before the change can't make `refuse_refresh` compare against None.
- Transactions: the commits are in the service, the repositories don't commit, and the router has no rules.
  Error codes are existing keys (`token_expired`, `unauthenticated`), in the §12 body.
- The admin BFF (`workoutiq-admin/src/server/auth.ts`) refreshes by body 30 s before the access token ends.
  `lastSeen` moves only on forwarded calls, every 60 s at most. So with the default settings, 45 min = 30 + 15
  holds with about 30–90 s to spare.

## Findings

### S1 should-fix: a password change can restart a sign-in that ended while it ran
`app/services/auth.py:431-450` (`change_password` / `staff_session_end`), `app/repositories/tokens.py:28-46`.
The liveness check (`staff_session_end`) reads the row without a lock, before `check_own_password` and
`hash_password` (Argon2, about 100–200 ms). `start_session` then upserts a new live family without checking again.
- Failing scenario (reproduced, R1): an admin has two tabs open. Tab 1 submits a password change, and tab 2 signs
  out during the hash. The logout commits (`revoked_at` set), then the change returns 200 with a new live admin
  family: `row revoked_at: None`. The requirement says an ended sign-in can't be restarted through a password
  change. The same window lets a concurrent `admin/login` from another device be silently replaced:
  `change_password` drops the `replaced` value that `start_session` returns, so that sign-in's access tokens are
  never blocked.
- Fix: check after the slow work, under the lock `tokens.start` already takes on `users`. For example, give
  `tokens.start` a `continuing: uuid.UUID | None` argument. When it is set and the locked old row isn't that live
  family, return without writing. The service then raises `UNAUTHENTICATED` and rolls back, so the password isn't
  changed either. The new expiry can be read from that same locked row (`old.expires_at` for admin). This replaces
  `staff_session_end` and its fourth copy of the "live row" test; the others are `tokens.start:30`,
  `refuse_refresh:291` and `staff_session_end:443`. Do the check for both clients (see N1).

### S2 should-fix: the idle bound doesn't follow from the access-token bound it depends on
`app/core/config.py:55-62`. `ADMIN_IDLE_MINUTES` accepts 5–60 and `ACCESS_TOKEN_TTL_S` accepts 60–900, each on its
own. But the server's idle clock only moves on refresh, and an active admin refreshes only once per access-token
life. The comment's reason for 45 (30 admin idle + 15 access life) needs `idle >= access life + 30 min`.
- Failing scenario: `ADMIN_IDLE_MINUTES=10` (in range) with the default `ACCESS_TOKEN_TTL_S=900`. A busy admin
  refreshes at minute 14.5, which is more than 10 minutes after the last refresh, gets `401 token_expired`, and the
  sign-in is revoked. Every busy admin is signed out every 15 minutes. With `ADMIN_IDLE_MINUTES < 15`, an access
  token also stays valid after the idle cut-off, so `staff_session_end` (it doesn't check idle) lets a password
  change restart an idle-ended sign-in with a fresh `last_used_at`.
- Fix: add one `model_validator`: `admin_idle_minutes * 60 >= access_token_ttl_s + 30 * 60` (the admin's
  `IDLE_LIMIT_S`). With the 900 s cap, that means a bound of 45–60, so it would be simpler to set
  `Field(45, ge=45, le=60)` and say why. Add a test for the combination, and update CONFIGURATION.md ("5–60") and
  the `.env.example` comment to match.

### S3 should-fix: nothing tests "an ended sign-in can't be restarted through a password change"
`tests/integration/test_single_session.py:190-216`. The new tests cover keeping the client and keeping the end. No
test sends a password change on a revoked, expired, replaced or idle-ended admin sign-in. The mutation above (all
four checks in `staff_session_end` removed) leaves the whole suite green.
- Fix: add a test where the row is revoked (or replaced by a second login, or past `expires_at`) and the Redis
  block is missing (monkeypatch `revoked_key`, as `test_a_redis_outage_while_blocking_does_not_fail_the_sign_in`
  does). `POST /password/change` with the old access token must return 401 `unauthenticated`, and the row must
  stay revoked or keep the other family. Also add the S1 race as a test: hold `hash_password` on an
  `asyncio.Event`, log out, release, and expect 401 with the row still revoked.

### S4 should-fix: admin sign-ins started before this change still last 30 days
There is no migration in the change. `rotate` keeps `row.expires_at`, so an admin row written before the deploy
(`expires_at = login + 30 days`) stays refreshable for up to 30 days. The idle limit still applies.
- Failing scenario: a staff member signs in the day before the deploy and the admin server keeps refreshing (it is
  in use every day). The backend sign-in lives until day 30, but the requirement is "admin sign-ins end 12 h after
  sign-in". The BFF's own 12 h cap is described as the thing the backend is a backstop for, and a stolen refresh
  token used directly against the API isn't bound by it.
- Fix: a new one-statement data migration:
  `UPDATE refresh_tokens SET expires_at = LEAST(expires_at, created_at + interval '12 hours') WHERE client = 'admin' AND revoked_at IS NULL`.
  `created_at` is reset on each sign-in, so it is the sign-in time. The downgrade is a no-op, with a note.
  Alternatively, write in DEPLOY.md that this was accepted.

### N1 nit: a phone password change on an ended sign-in also restarts it
`app/services/auth.py:431`: the guard runs only when `caller.client == "admin"`. Reproduced (R3): a phone row
revoked in the DB, with the Redis block failed (which is logged, not raised) → `POST /password/change` returns 200
and a fresh 30-day sign-in. The impact is low, because the caller needs the current password and could sign in
anyway. But the requirement is worded for any sign-in, and one check for both clients is simpler (it falls out of
the S1 fix).

### N2 nit: the bound tests aren't at the edges
`tests/test_config.py:233-249` uses far-out values (`3600`, `365`, `120`). A wrong bound such as `le=3599`, `le=364`
or `le=119` would still pass. Test 59/60/900/901, 0/1/90/91, 0/1/12/13 and 4/5/60/61 (or the S2 bounds), with
the in-range values loading.

### N3 nit: refused at exactly 45:00 of idle
`app/repositories/tokens.py:74` (`last_used_at > admin_used_since`) and `app/services/auth.py:293` (`<=`) refuse a
refresh at exactly 45 min. The requirement is "unused for more than 45 min". R4 reproduced 401 at 45:00 exactly.
The difference is microseconds, but if the doc wording matters, use `>=` in the repo and `<` in the service, or
reword the docs to "45 min or more".

### N4 nit: cookie `max-age` isn't the sign-in's real end
`app/api/v1/auth.py:185`. Every cookie response sets `wiq_rt` to 12 h. After a refresh at hour 11, or a password
change that keeps the original end, the cookie outlives the token. A phone sign-in in cookie mode (allowed:
`test_a_phone_password_change_by_cookie_stays_mobile`) gets a 12 h cookie for a 30-day token, so the comment
"cookies are the admin's only" isn't true. It is harmless because the server refuses anyway. Either put
`refresh_expires_in` on `Tokens` and use it here, or drop the comment.

### N5 nit: docs
- `docs/API.md:160` (password change) doesn't list 401 `unauthenticated` for a sign-in that has ended.
- `docs/DATA_MODEL.md:89` `revoked_at` reasons: add "admin idle limit".
- CONFIGURATION.md / `.env.example` "5–60": update with S2.

## Simplicity
- Small and readable overall. `session_life` and the `admin_used_since` argument are fine.
- The "is this row a live sign-in" test now appears in four places (`tokens.start:30`, `refuse_refresh:291`,
  `staff_session_end:443`, and the `rotate` WHERE). The S1 fix removes `staff_session_end`.

## How the repros were run
The scratch files are not in the repo:
- `/tmp/claude-1000/s/154577317252/scratchpad/rev/repro/test_rev_staff.py`
- `/tmp/claude-1000/s/154577317252/scratchpad/rev/repro/mutate_plugin.py`

Command:
`PYTHONPATH=.:<repro dir> ENV=dev DATABASE_URL=…/workoutiq_test REDIS_URL=redis://localhost:6379/2 CACHE_REDIS_URL=redis://localhost:6379/10 uv run pytest -p tests.conftest <file> --rootdir=. -c pyproject.toml --no-cov`
(add `-p mutate_plugin` for the mutation run).

## Full suite
`uv run pytest --cov=app` (brief's env, test DB `workoutiq_test`, Redis 2/10):
`2524 passed, 18 skipped, 9 xfailed, 16 warnings in 2097.77s (0:34:57)`, coverage `TOTAL 11947 254 98%`.
The xfails are existing content drifts, such as `copy_admin.json` upload-refusal keys, and are unrelated to this change.

## Fix status (2026-12-23, backend-engineer; all approved by the user)
- **S1 fixed.** The liveness check moved under the sign-in lock, after the password hash: `tokens.lock` (`app/repositories/tokens.py:13`) locks the `users` row and now the token row too; `AuthService.start_session(…, continuing=)` (`app/services/auth.py:234`) refuses with 401 `unauthenticated` and rolls back (password unchanged) unless the locked row is the caller's live family, not past its end and, for staff, not idle. Admin keeps the locked row's `expires_at`. `staff_session_end` is gone. The `replaced` value: with the check, the only family a password change can replace is the caller's own, which is blocked (`change_password`, `auth.py:448`).
- **S2 fixed.** `ADMIN_IDLE_MINUTES` is `Field(45, ge=45, le=60)` with the reason (`app/core/config.py:62`); `.env.example`, CONFIGURATION.md updated.
- **S3 fixed.** Tests: ended sign-in × {signed out, past its end, idle} × {admin, phone}, a newer sign-in elsewhere, and the race (logout during the hash, both clients), each asserting 401 and an unchanged password hash (`tests/integration/test_single_session.py:272-345`). Mutation (the check removed): 8 tests fail.
- **S4 fixed.** Migration `0007_admin_sign_in_end.py` (`LEAST(expires_at, created_at + 12 h)` for live admin rows; downgrade no-op). Test: `tests/integration/test_admin_sign_in_end_migration.py`.
- **N1 fixed** (one check for both clients, falls out of S1).
- **N2 fixed.** Edge tests 59/60/900/901, 0/1/90/91, 0/1/12/13, 44/45/60/61 (`tests/test_config.py`).
- **N3 fixed.** Refused only when strictly older than 45 min: `rotate` accepts `last_used_at >= cutoff`, `is_idle` is `<` (`auth.py:309`). Test at exactly 45:00 for refresh and password change.
- **N4 fixed.** `Tokens.refresh_expires_in` (excluded from the JSON, `app/schemas/auth.py:137`) sets the cookies' max-age to the sign-in's time left (`app/api/v1/auth.py:183`); the wrong comment is gone.
- **N5 fixed.** API.md (password change 401, refresh, `Tokens`), DATA_MODEL.md (`revoked_at` reasons, `expires_at`, staging uploads), CONFIGURATION.md (45–60, `STUCK_UPLOAD_HOURS`), ARCHITECTURE §6.
