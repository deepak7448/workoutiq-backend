# Staff session changes: security review, 2026-12-23

> **2026-12-25:** the user removed the staff idle sign-out (the 45 min idle limit, `ADMIN_IDLE_MINUTES`); the 12 h
> limit is kept. The idle findings below are history.

**Scope.** The backend fixes for sign-in review R1, R2 and R5 (`workoutiq-admin/docs/SIGNIN_REVIEW_2026-12-23.md`), in these files:
- `app/core/config.py`
- `app/repositories/tokens.py`
- `app/services/auth.py`
- `app/api/v1/auth.py`
- `.env.example`
- `tests/integration/test_single_session.py`
- `tests/test_config.py`

For context I also read the admin's `src/server/auth.ts` and `src/shared/lib/api/sessionLimits.ts`, which show how the admin calls refresh and logout.

**Method.**
- I read the code itself and did not rely on its comments.
- I ran no live server, read no `.env`, edited no code and made no git writes.
- Probes ran as scratch pytest files against the test database (`ENV=dev`, `workoutiq_test`, Redis 2 and 10).

## Verdict: PASS

There are no critical, high or medium findings. There are 4 low findings, 3 info items and 5 test gaps. Every intended behaviour holds under the default settings and without concurrency. The low findings are edge cases:
- a settings combination that the new bounds still accept;
- a race in the password change;
- the old I2 (an access token that outlives the 12 h end), which is still open.

### Test runs (real output)
- `uv run pytest tests/integration/test_single_session.py tests/test_config.py -q`: **162 passed in 14.25s**.
- Scratch probes (`test_staffprobe.py`): 4 passed. The values they printed:
  ```
  P1 /me at 6 min 200 pw change on idle sign-in 200
  P1 revived row last_used_at moved True revoked None
  P1 active staff refresh at access expiry-30s with idle=5: 401 token_expired
  logout in the middle 204
  P2 change 200 row revoked_at None client admin
  P2 refresh of revived 200
  P3 /me 14 min after the 12h end 200 refresh 401 token_expired
  ```

## Findings

| ID | Severity | file:line | Attack / failure scenario | Fix | Type |
|---|---|---|---|---|---|
| S1 | Low | `app/core/config.py:55,62`; `.env.example:29`; `app/services/auth.py:439-450` | **The settings bounds accept an idle limit shorter than an access token's life.** The bounds are checked one at a time: `ADMIN_IDLE_MINUTES` may be 5–60 and `ACCESS_TOKEN_TTL_S` up to 900. Nothing enforces the rule in the comment, idle ≥ the admin's 30 min + one access-token life. `.env.example` even advertises "5-60". **Probed with idle = 5 and access = 900 s:** (a) **Active staff are signed out wrongly.** The admin refreshes only 30 s before the access token runs out, at about 14.5 min, and the backend refuses that refresh: 401 `token_expired`, and the family is revoked. Every staff member is signed out about 15 minutes after each sign-in. (b) **An idle sign-in can be revived.** A still-valid access token can call `/auth/password/change`. `staff_session_end` checks the family, `revoked_at` and `expires_at`, but not idle, so the idle sign-in starts again with a fresh `last_used_at` (probe: 200, row live). This needs the current password, so it is not an escalation. | Add a `model_validator`: `admin_idle_minutes * 60 >= access_token_ttl_s + 30 * 60` (the admin's `IDLE_LIMIT_S`). Or simply raise the lower bound to 45. Fix the `.env.example` comment. In `staff_session_end`, also refuse `row.last_used_at <= now - admin_idle_minutes` (401 `unauthenticated`), so the password change follows the same rule as refresh. Add a test for each. | safe fix. The default (45) stays; this only narrows the values the server accepts. |
| S2 | Low | `app/services/auth.py:431-436` (check), `:235-246` + `app/repositories/tokens.py:13-46` (write) | **A race in the password change can revive a signed-out sign-in.** `staff_session_end` reads the row without a lock. The password check then takes about 50 ms of Argon2, and `start_session` overwrites the user's row with a new live family, whatever the row holds by then. **Probed:** a logout committed between the check and the write gives `logout 204` → `password change 200` → row `revoked_at None` → refresh 200. A sign-in the staff member just ended is live again. The same window has two more effects. (a) A sign-in made on another device in between (for example on the phone) is overwritten silently: `start_session`'s `replaced` is dropped (`new_tokens, _ = …`), so that device's access tokens are not blocked for their remaining ≤15 min, and the "new sign-in" email isn't sent. (b) The phone path has no row check at all, so a phone logout that races a password change revives the phone sign-in with a fresh 30 days. Every case needs the caller's current password, so this does not let an outsider in. But it breaks the rule "an ended or replaced sign-in can't be revived through it", and the same person's sign-out doesn't hold. | Do the check under the lock that `tokens.start` already takes. For example, give `start` an `expect_family` argument. After locking the `users` row, it re-reads the token row and returns a "gone" marker unless the row is that family, not revoked, not expired and (for admin) not idle. The service then raises 401 `unauthenticated`. Use it for both clients in `change_password`. Then `staff_session_end` only needs to return `expires_at`, read under the same lock. Keep `replaced` and call `block_families` when it isn't the caller's own family. | safe fix |
| S3 | Low (was I2) | `app/services/auth.py:313-327` (`token_pair`, called from `refresh:281` and `start_session:246`) | **An access token outlives the 12 h end.** Access tokens always get the full `ACCESS_TOKEN_TTL_S`. **Probed:** a refresh 10 s before `expires_at` gives an access token, and `GET /me` with it is still 200 fourteen minutes after the 12 h end (the refresh itself is 401 `token_expired`). The admin stops at 12 h on its own, so this only matters for a raw access token taken from the admin server's memory or from a decrypted JWE. The same applies to the 30-day phone end. | `ttl = min(access_token_ttl_s, row.expires_at - now)` in `token_pair`, for refresh and password change (pass `expires_at` in). Return the real `access_expires_in`, so the admin and the phone refresh on time. | safe fix |
| S4 | Low | `app/services/auth.py:283-297`; `:364-372` | **The end of a staff sign-in leaves no trace.** That covers an idle end, a theft detection (`token_reused`), a replacement and a logout. Nothing is logged or audited. On an idle row a reused (stolen) token is answered `token_expired`, not `token_reused`, so the one signal that told a stolen copy apart is folded into idle. The outcome is the same: the family ends. But with no log line either way, there is nothing to alert on, and for staff accounts that is the event most worth seeing. This existed before for `token_reused`; the idle change only makes it less visible. | One structured log line in `refuse_refresh`: `log.info("refresh_refused", reason=idle\|reused, client=row.client, user=<hashed id via log_hash_salt>)`. No token, email or IP. Optionally an `audit_logs` row for staff (`session.idle_end` / `session.token_reused`). | safe fix (log line); the audit row needs approval (it is a new audit action and is kept for 2 years) |
| I1 | Info | `app/api/v1/auth.py:185,198,205` | The cookie path still sets the `wiq_rt` and CSRF cookie Max-Age to a full 12 h on every rotation (old I7). Harmless: the JWT `exp` and `expires_at` rule, and the admin now refreshes by body. | Optional: Max-Age = `expires_at - now`. | safe fix (optional) |
| I2 | Info | admin `src/server/auth.ts:24,129`, `sessionLimits.ts:6`, backend `config.py:62` | **The backend's 45 min is barely above the admin's real worst case.** The admin refreshes 30 s early (`REFRESH_EARLY_MS`), so its last call without a refresh is at most 14.5 min after the backend's `last_used_at`. Its own idle limit then allows a next call up to 30 min later, i.e. 44.5 min after `last_used_at`. The margin is 30 s minus the request latency. Clock offsets don't matter, because each side measures its own elapsed time. It holds today, but any of three numbers in two repos can break it silently: the admin's idle limit going up, the early refresh going down, or the access life going up while the idle setting stays. | Note the dependency in both repos. S1's validator covers the backend side. Optionally add a backend margin, e.g. a lower bound of `access + 30 min + 1 min`. | safe fix (comment / validator) |
| I3 | Info | `app/services/auth.py:283-297` | Parallel or retried refreshes on an idle row each run `refuse_refresh`. The first revokes the row and answers `token_expired`. Later ones answer `token_expired` (if they read the row before the revoke) or `unauthenticated`. Both are 401, which the admin turns into "signed out". No false `token_reused`: idle is checked before reuse. | none | — |

### Test gaps

| ID | Gap | Add |
|---|---|---|
| T1 | `staff_session_end` has no tests. Nothing checks that a password change on an admin sign-in that was **logged out**, **replaced** (signed in on the phone since), **past 12 h** (access token minted just before) or **idle** answers 401. Removing the check would pass the suite. | One test per branch, using a still-valid admin access token. |
| T2 | The idle test checks `revoked_at` and that a retry gets `unauthenticated`, but not that `revoked_fam:{fam}` is set, i.e. that the sign-in's access tokens stop at once. | Assert the Redis key, or that `GET /me` with the last access token gives 401 after the idle refusal. To have a still-valid access token at that point, run it with idle < access, or call `refuse_refresh` directly. |
| T3 | No test of the cross-check between settings (S1). | `ADMIN_IDLE_MINUTES=5` with `ACCESS_TOKEN_TTL_S=900` must fail to load. |
| T4 | No race test for the password change against a logout or a sign-in (S2). | Monkeypatch `hash_password` to run the logout in the middle, as in the probe, and expect 401 and the row still revoked. |
| T5 | The idle end is tested only by **body** refresh. The cookie refresh (204 path) of an idle admin row isn't covered. It is the same service code, so the risk is low. | One cookie-refresh case: 401 `token_expired`, no `Set-Cookie`. |

## Verified OK

**12 h cannot be extended**
- `rotate` never writes `expires_at`. Its WHERE has `expires_at > now`, and the new refresh JWT's `exp` is `row.expires_at` (`refresh_token(…, row.expires_at, …)`).
- 18 refreshes, 40 min apart, kept `cli=admin` and `expires_at`, and at 12 h + 1 s the answer was 401 `token_expired` (repo test).
- The grace path (`just_replaced`) needs `rotated_at > now − 15 s` and doesn't move `rotated_at`, so it can't stretch. It is under the same idle and expiry conditions as rotation.
- A password change on an admin sign-in passes the old `expires_at` into `start_session` (`ends_at`); the test checks this.
- Its only remaining holes are S1(b) and the S2 race.

**Idle**
- The idle condition is inside the atomic UPDATE (`client != 'admin' OR last_used_at > now − idle`), so parallel refreshes can't slip past it. Postgres re-checks the WHERE on the locked row.
- `refuse_refresh` uses the exact complement (`<=`).
- Every successful rotation and every sign-in sets `last_used_at`. The grace path moves it by at most the 15 s after a real rotation, so it can't keep an idle sign-in alive.
- `last_used_at` is NOT NULL (`0001_initial_schema.py:868`), so the comparison never meets NULL.
- Boundary in the repo test: 45 min − 1 s gives 200, 45 min + 1 s gives `token_expired`, and the retry gives `unauthenticated`.

**Idle can't be used for DoS by an attacker**
- Reaching `refuse_refresh` needs a refresh JWT that verifies (signature, issuer, type and `exp`) and that belongs to the **live** family.
- Another family's token gets `session_replaced` and revokes nothing.
- An attacker can't make someone else's row idle. Staff stay active by refreshing, which only the token holder can do.
- No new path revokes a family without its token.

**Active staff are not signed out wrongly (defaults)**
- The admin's worst case is 44.5 min against the backend's 45 (I2).
- `lastSeen` is written at most once a minute and only lags, which makes the admin sign out earlier, never later.

**Phone unchanged**
- The idle clause skips `client != 'admin'`; a refresh after 3 days is 200, `mobile`.
- The life is still 30 days, and the grace, theft and replaced logic is untouched (repo tests: grace not stretchable, an old token after 15 s gives `token_reused`, a logout inside the grace still ends the sign-in).

**No path turns a phone sign-in into an admin one, or back**
- `cli` comes from `row.client` on refresh (`auth.py:281`), whether the token arrives as a cookie or in the body.
- On a password change it comes from `caller.client`, the signed `cli` claim (`auth.py:431,435`).
- The `Authorization` header now only chooses the answer shape (`api/v1/auth.py:156`).
- The tests cover a phone token sent as a cookie (stays `mobile`) and an admin token sent as Bearer (stays `admin`, same end).
- `tokens.start` overwrites `client` with each new sign-in.
- Google sign-in goes through `sign_in`, i.e. `mobile`.

**Bounds**
- `Field(ge, le)` on all four lifetimes.
- `hide_input_in_errors=True` keeps values out of the startup error.
- There are tests for each out-of-range value and for the defaults.
- `.env.example` has placeholders only.

**Error answers and logs**
- An idle end answers the same `token_expired` as the natural 12 h end, and a retry `unauthenticated`. Nothing new leaks to a caller who doesn't already hold the token.
- No new log lines. The only log line in the changed code (`family_block_failed`) carries `reason` and `error_type` only: no token, email or id.

**Revoke and block**
- An idle end revokes the row and commits before the Redis block (`block_families`), so a Redis outage can't undo it.
- The block's TTL equals the longest access token's life.

**The admin forwarder still works**
- It refreshes by body and treats any 401 as "signed out" (`auth.ts:107`), so it handles the idle answer.
- Its idle sign-out calls `/auth/logout`, which ends the family even if a thief rotated the token meanwhile.

**Docs updated**
- ARCHITECTURE §6 (lines 294, 325, 360-362), API.md lines 156 and 160, CONFIGURATION.md lines 233-234 and DATA_MODEL.md line 88 describe the 12 h end, the 45 min idle limit, the bounds and the client rule. CONFIGURATION.md line 234 repeats "5–60" (see S1).

## Needs a user decision
- S4: should staff sign-in ends (idle, theft, replaced) also write an `audit_logs` row (kept 2 years), or is a log line enough?
- S1: the exact lower bound, if not "admin idle (30 min) + access token life". With the defaults that is 45, the value you approved.
- Still open from the earlier review: R3, the backend part. Should a `pending` upload expire? Until it does, the admin's 10-minute poll deadline is the only guard.

## Fix status (2026-12-23, backend-engineer; all approved by the user)
- **S1 fixed.** `ADMIN_IDLE_MINUTES` bounded 45–60 (`app/core/config.py:62`); a password change also refuses an idle staff sign-in (under the lock, see S2). `.env.example` and CONFIGURATION.md say 45–60.
- **S2 fixed.** The check runs in `start_session(…, continuing=)` (`app/services/auth.py:234`) after `tokens.lock` (`app/repositories/tokens.py:13`), which now locks the token row as well as the `users` row, so a logout or refresh sent meanwhile waits and then finds its family gone. Both clients. Not live → rollback, 401 `unauthenticated`, password unchanged. A replaced other-device sign-in can no longer happen through a password change (the check requires the caller's own family), so the only replaced family is the caller's, which is blocked.
- **S3 fixed.** `token_pair` (`auth.py:334`) caps the access token at the sign-in's end and returns the real `access_expires_in`; applies to refresh, sign-in and password change, phone and admin.
- **S4 fixed (log only, user decision: no audit row).** `sign_in_ended` with `reason` (`idle`, `reused`, `replaced`) and a salted hash of the user id (`hash_for_logs`); no email, token or IP (`auth.py:312`, called at `:218` and `:330`). `reason`/`user` are not in `REDACTED_KEYS` and carry nothing secret.
- **I1 fixed.** Cookie max-age = the sign-in's time left (`app/api/v1/auth.py:183`).
- **I2 covered** by the S1 bound (idle ≥ 30 + access life).
- **R3 backend part fixed.** The nightly `purge_expired` rejects an upload still `pending` 1 h after it was queued (`STUCK_UPLOAD_HOURS`, a code constant like `LOST_EXPORT_HOURS`; `app/services/retention.py:43,133,155`), through the worker's own `give_up`, so a video gets `upload_failed` and an empty slot `failed`.
- **Tests T1–T5 added** (`tests/integration/test_single_session.py`): T1 ended/replaced/idle password change, T2 the `revoked_fam` key after an idle end, T3 the bound edges (`tests/test_config.py`), T4 the logout race, T5 idle cookie refresh.
