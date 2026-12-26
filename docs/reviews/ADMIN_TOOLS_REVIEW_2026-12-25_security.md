# Admin tools (2026-12-25): security and privacy review

Reviewer: security-auditor. I read the code itself and probed it against the test DB (`workoutiq_test`, Redis 2/10).
I made no code edits.

**Verdict: CHANGES REQUESTED.** 0 critical, 0 high, 3 medium, 7 low, plus residual-risk notes.

## Scope read
- `app/services/admin/exercise_csv.py`
- `app/api/v1/admin_catalogue.py`
- `app/services/admin/top_bar.py`
- `app/api/v1/admin_top_bar.py`
- `app/services/admin/content.py`: bulk and the create/update/check path the import reuses
- `app/repositories/admin.py`: search, notifications, summaries
- `app/repositories/admin_content.py`: export query, summaries, searches
- `app/core/pagination.py`
- `alembic/versions/0004_notifications_seen.py`
- `app/models/auth.py`
- `app/services/auth.py`, `app/repositories/tokens.py` and `app/core/config.py` (the D-25 regression check)
- `app/clients/storage.py`
- the callers of all of the above:
  - `retention.delete_files` and `sweep_files`
  - `uploads.py` and `admin/media.py` log calls
  - `core/logging.py` redaction
  - `api/deps.py`: `rate_limit`, `admin_access`, `file_body`
  - `api/v1/__init__.py` body limits
  - `middleware/body_limit.py`

## Verification output
- Repo tests: `pytest tests/admin/test_admin_tools.py tests/integration/test_single_session.py tests/unit/test_storage_delete.py` → **79 passed in 69.47s**.
- Layer check: `check_layers: OK (197 files)`.
- Secrets grep over `app/` and `alembic/`: no hits.
- pip-audit: not run (no network in this review).
- Probes, using scratch tests outside the repo with the repo fixtures:

| Probe | Result |
|---|---|
| Preview of 1000 new rows | 200 in **6.79 s**; a single `POST /exercises` sent meanwhile waited **6.51 s** (201) |
| Apply of the same 1000 rows | 200 in **5.55 s** |
| Preview token TTL in Redis | 900 s |
| Editor demoted to support between preview and apply | apply **403** |
| 5 parallel applies of one token | `[200, 404, 404, 404, 404]` (GETDEL single use) |
| Other staff member's token / unknown token | 404 / 404 (repo test) |
| Formula cells | `=…` as the first list item exported as `'=…`; later list lines, leading-space ` =1+1` and full-width `＝cmd` / `－1` exported as is |
| Search as support: `%_`, two spaces, exact email | `[]`, `[]`, one user hit with the email as subtitle (same as the Users list) |
| Search as content_editor by email | `[]` (no `users.view`) |
| Notifications as content_editor | none (no `reports.view`, no own videos) |
| `import_lines` on a 4 MB file of `a\n` lines (in-process) | **0.89 s on the event loop, +176 MB RSS**, then refused `rows too_large` |
| `import_lines` on 4 MB of `MZ` | 0.53 s, refused `file_unreadable` |
| `S3Storage(bulk_delete=False)` where one `delete_object` raises `AccessDenied`, through `retention.delete_files` | **`ClientError` escapes**; the two keys that were deleted are not reported as gone |

## Findings

### Medium

**M1. Off-AWS single deletes no longer raise `DeleteFailed`, which breaks the retention sweep's per-file isolation (DPDP erasure). This is the production path.**
- Where:
  - `app/clients/storage.py:110-113` and `:122-123`
  - consumer `app/services/retention.py:69-85` (`delete_files` catches only `DeleteFailed`)
  - `:88-107` (`sweep_files`)
- Scenario:
  - DECISIONS D-1 (2026-12-18) puts production on Supabase Storage, so `bulk_delete=False` is the live code.
  - One object that storage refuses for good (AccessDenied, a policy, a bad key) makes `asyncio.gather` raise a raw `ClientError`.
  - `delete_files` doesn't catch it, so `remove(gone)` never runs for the files that were deleted in the same batch, and the whole sweep (uploads / export files) fails.
  - This repeats every night. Rows that point at files never leave, the purge counters stall, and the per-file isolation from the Phase 10 fix round is lost.
  - The probe confirmed it: `ClientError … AccessDenied`, deleted `['users/u1/a', 'users/u2/c']`, none reported as gone.
- Fix:
  - In the single-delete branch, use `gather(..., return_exceptions=True)`.
  - Treat `NoSuchKey`/404 as deleted.
  - Count the other exceptions and `raise DeleteFailed(count)` with the count only, never the key.
  - Add a unit test next to `test_off_aws_each_key_is_deleted_on_its_own` with a client that refuses one key: expect `DeleteFailed("1")`, the other keys deleted, and `delete_files` returning their row ids.

**M2. The CSV preview parses the whole file, without a bound, on the event loop: about 176 MB and about 0.9 s per 4 MB file before the row cap applies.**
- Where:
  - `app/services/admin/exercise_csv.py:143-148` (`list(csv.reader(...))`) and `:181-191` (the row cap is checked after the full parse)
  - `text_of` `:128-140` (`decode`, regex, `has_marker` with `has_pe_header`), which runs synchronously inside `async preview` (`:229-230`)
- Scenario:
  - A staff account with `exercises.create` + `edit` (or a stolen admin cookie) sends 4 MB of short lines.
  - Each request blocks every request on the process (health checks, phone sync) for about 1 s and adds about 176 MB RSS. The code itself says the smallest server is 500 MB (`file_checks.CHECK_THREAD` comment).
  - The bucket allows 20 an hour per staff member, and several staff accounts multiply it.
  - Nothing reaches the database, but on a 500 MB FastAPI Cloud instance it risks an OOM restart.
- Fix:
  - Iterate the reader and stop with `rows too_large` once you have `MAX_ROWS + 1` non-empty records, so the 1001st row stops the parse.
  - Also cap columns per record, e.g. `len(record) > len(COLUMNS) + len(READ_ONLY)` → refused.
  - Run `import_lines` in a worker thread: the existing `CHECK_THREAD`, or `asyncio.to_thread` with the same one-at-a-time semaphore. That way one file never blocks the loop and two never parse at once.

**M3. A 1000-row preview or apply holds the global `admin:exercises` advisory lock and the row locks for about 6-7 s.**
- Where:
  - `exercise_csv.py:280-287` (`run` takes `repo.lock(..., "admin:exercises")` plus `FOR UPDATE` on every listed exercise, then about 10 queries a row)
  - `preview` `:235-236` (held until the rollback)
  - `apply` `:271-278`
- Scenario:
  - Measured: preview 6.79 s and apply 5.55 s for 1000 creates. A concurrent single create waited 6.51 s.
  - One editor previewing in a loop (20 an hour, each up to about 7 s of exclusive lock) or several editors together stall every exercise create/update for everyone.
  - The preview also takes `FOR UPDATE` row locks on real exercises for work that is then thrown away.
- Fix (pick one):
  - Make the preview lock-free. Run the same checks without `repo.lock` and without `FOR UPDATE`, which `exercises_by_key` takes unconditionally. The preview saves nothing, and apply re-runs everything under the lock and fails with `import_outdated` on any drift.
  - Or batch the per-row lookups (name/slug `taken` in one query per file, equipment keys once) so apply's time under the lock drops to well under a second.
  - In either case, set `SET LOCAL lock_timeout` on the single update path, so a waiting editor gets a clean 409/503 instead of a hung request.

### Low

**L1. The new storage error-code logging is a no-op, because `code` is a redacted log key.**
- Where:
  - `app/core/logging.py:30` (`"code"` in `REDACTED_KEYS`)
  - callers `app/services/uploads.py:170,184,433` and `app/services/admin/media.py:153` (`code=error_code(exc)`)
- Scenario: the field is dropped from every log line, so ops never see `AccessDenied` or `NoSuchBucket`. Nothing leaks, but the change does nothing.
- Fix: rename the field to `storage_error=error_code(exc)`. It is a storage-controlled short string with no key or PII, so it is safe. Add a log-capture test.

**L2. CSV formula escaping covers only the OWASP minimum.**
- Where: `exercise_csv.py:59` and `:64-70`
- Scenario:
  - Leading-space (` =1+1`) and full-width `＝ ＋ － ＠` cells are exported as is.
  - Excel and Sheets don't evaluate them today, but some locales and IMEs convert full-width forms on edit, so a re-saved file can turn them into formulas.
  - Round-trip side effect: a value that really starts with `'=` loses its quote on import (data change, not security).
- Fix:
  - Escape cells whose first non-whitespace character is in `= + - @ ＝ ＋ － ＠`, or tab/CR.
  - In `plain_cell`, strip only the quote that `safe_cell` adds. The current rule does that already; extend the set to match.

**L3. Bulk actions commit and bump the catalogue version once per id: up to 100 version bumps per request and 120 requests a minute.**
- Where: `content.py:294-310` (each `act` → `done` → `save` → `bump_catalog_version`)
- Scenario: one bulk publish of 100 changes the public catalogue ETag 100 times. That invalidates phone and CDN caches and makes cold snapshot rebuilds; the earlier review noted the snapshot has no single-flight on a miss. Staff-only, so it is a self-DoS risk rather than an attack.
- Fix: bump once at the end when any item was done. Write a version-only commit after the loop, or bump inside each item's transaction only on the last one.

**L4. A staff member's own data export lacks `user_roles` (role, `granted_by`, the new `notifications_seen_at`).**
- Where: `app/services/export.py` (no `UserRole` read)
- Scenario: under the DPDP right of access, a staff member who asks for their data doesn't get their role or their admin activity timestamp. Deletion is fine: `user_roles.user_id` is `ON DELETE CASCADE`, so the purge removes the row.
- Fix: add `{role, granted_at, notifications_seen_at}` to the export when the person has a row.

**L5. The top-bar user search with 2 letters is a sequential scan.**
- Where: `app/repositories/admin.py:106-112`, `:406-416`
- Scenario: pg_trgm can't use the trigram index for patterns under 3 characters. The Users list's `q` already allows 1 character (`SearchText min_length=1`), so this adds no new exposure. The bound is the admin bucket, 120 a minute per staff member.
- Fix (optional): require 3 or more characters for the name match (keep exact-email lookup at any length), or apply it to both search and the list.

**L6. `ImportRow.name` echoes the raw cell without validation, up to the csv field limit (128 KB) per error row.**
- Where: `exercise_csv.py:173` and `:239`
- Scenario: the response is bounded by the 4 MB body, and React escapes it, so the effect is only cosmetic.
- Fix: `name=values["name"].strip()[:120]`.

**L7. Search reads of people aren't audited (deliberately: no `user.view` row).**
- Where: `top_bar.py` docstring; `search_users`
- Scenario: an exact-email search by support confirms whether an account exists and shows its id, with no access log. This is the same as the Users list and is the known DPDP gap from 2026-12-23 ("list/search reads not audited"). It is not new.
- Fix: listed under decisions below.

## Checked and OK

**RBAC on every new route:**
- `GET /exercises/summary` and `GET /exercises/export.csv`: `exercises.view`.
- `POST /exercises/bulk`: `exercises.publish`, plus `exercises.delete` for `delete` (repo test).
- `POST /exercises/import`: `create` (dependency), then `require(edit)`; support gets 403.
- `POST /exercises/import/{token}/apply`: `create` + `edit`, re-checked live at apply. The demoted-editor probe got 403.
- `GET /search`, `GET /notifications` and `POST /notifications/seen`: `dashboard.view`.
- `require_perm` refuses a phone (`cli != admin`) token.

**Search:**
- Each type is gated by its list permission. The editor gets no user hits.
- It returns only `(id, name, email)` of verified, non-deleted accounts, which is what the Users list shows.
- `q` is 2-80 characters with no NUL. `%` and `_` are escaped in names; exercises use `icontains(autoescape=True)`.
- `q` never reaches logs: the access log uses the route template, not the query string.

**Notifications:**
- Reports show only to `reports.view`, and only `{id, type, created_at}` (no reporter, no note).
- Videos are only the caller's own (`MediaUpload.user_id == staff_id`).
- Keyset paging with limit ≤ 500.
- `mark_seen` updates only the caller's row and needs CSRF.

**BOLA:** the only client-supplied ids are:
- catalogue keys (role-scoped, not owner data);
- the import token, which is bound to `staff` and checked after GETDEL.

So another staff member gets 404, and a used token is gone even on failure.

**Import token:**
- `secrets.token_urlsafe(24)`, with a path pattern of exactly 32 characters.
- TTL 900 s, single use (atomic GETDEL; the race probe got exactly one 200).
- Not logged: the route template is logged, not the path.

**Apply is all or nothing:**
- It runs in one transaction under the same lock.
- `expect` (`action` + `admin_edited_at`) is compared before the commit, giving 409 `import_outdated` (repo test).
- Every row goes through the single create/update checks (`check_exercise`, the `full` check for published rows), and none can change status, media or muscles.

**Upload rules:**
- Body capped at 4 MB by `ContentLengthLimitMiddleware`, the route's `max_body_size` and `read_capped`, with a timeout.
- Content is decided by the bytes only: puremagic sniff (any known type refused), strict UTF-8, control characters refused, the shared marker list, and `csv` with `strict=True` and the default 128 KB field limit.
- The refusal log holds the reason and a 12-character hash prefix only.
- Decompression doesn't apply.

**Audit:**
- One audit row per imported create/edit (`via=import`) and per bulk item (`via=bulk`).
- The preview's audit rows are rolled back (repo test).

**DoS bounds:**
- Bulk takes 1-100 unique ids.
- `page` ≤ 10000 on offset lists, and only on catalogue-size tables.
- Admin cursor ≤ 1000 characters.
- Export ≤ 1000 rows, with the count checked first.

**Migration 0004:** adds one nullable column and downgrades cleanly. The column is on a table that goes with the account (`ON DELETE CASCADE`).

**D-25 (no staff idle end): nothing else regressed.**
- `admin_refresh_token_ttl_hours` is bounded 1-12.
- `token_pair` caps both the refresh JWT `exp` and the access token at the sign-in's end.
- `tokens.rotate` still requires `expires_at > now`, `revoked_at IS NULL`, the right family and the right hash, with a 15 s grace.
- `refuse_refresh` still ends the family on reuse and logs `sign_in_ended reused` with a hashed user id.
- `start_session(continuing=…)` still checks liveness under the user lock, and an admin password change keeps the original 12 h end.
- No `ADMIN_IDLE_MINUTES` is left in code. Settings use `extra="ignore"`, so a stale env var doesn't break startup.
- `test_single_session.py` passes.

**Storage logging:** `DeleteFailed` carries only a count. `ClientError` text has the operation and code, not the key. `error_code` values are dropped anyway (L1).

## Residual risk (D-25, not re-litigated)
- An unattended, signed-in admin browser now stays usable for up to 12 h (before: 45 min of inactivity).
- Remaining controls:
  - the 12 h end;
  - sign-out, suspension and role change taking effect at once (Redis block + live re-read);
  - refresh reuse detection.
- With no staff MFA (open from 2026-12-23), a stolen cookie is good for the rest of the 12 h.
- Worth keeping in view:
  - staff MFA;
  - an alert on `sign_in_ended reason=reused` for staff accounts;
  - a "sign out everywhere" button for admins.

## Needs a user decision
1. **Audit of people search/list reads (L7):** should support's lookups (top-bar search, Users list) write an access-log row, e.g. `user.search` with the hit count but not the query? DPDP accountability favours yes; this is the same open item as 2026-12-23.
2. **Minimum search length for people (L5):** keep 2 letters, or require 3 for name matches?
3. **Staff MFA:** still open. It matters more now that D-25 removed the idle end.

## Fixed 2026-12-25 (backend-engineer)
- **M1:** `S3Storage.delete_each` (off AWS) tries every key with `gather(return_exceptions=True)`, counts a missing
  object (`404`/`NoSuchKey`/`NotFound`) as deleted, and raises `DeleteFailed(count)` for the refused ones (count
  only). `retention.delete_files` keeps per-file isolation again. Tests: `tests/unit/test_storage_delete.py`
  (one refused key, one missing key; retention returns the other rows' ids).
- **M2:** `records_of` reads records one at a time; `import_lines` stops one past `MAX_ROWS`, checks at most
  `len(ALL_COLUMNS) + 1` header columns, and runs in `file_checks.CHECK_THREAD` (one parse or image check at a
  time, off the event loop). 4 MB of `a\n` lines: 10.5 s / 223 MB peak before (under tracemalloc) → 0.05 s /
  21 MB.
- **M3:** the preview takes no `admin:exercises` lock and no `FOR UPDATE` (rows it changes are still locked by
  their own UPDATE until the rollback). Both preview and apply set `lock_timeout` 5 s: a preview then answers 503
  `unavailable`, apply 409 `import_outdated`. Equipment keys are read once per request instead of twice per row.
  1000 new rows, measured with a single create sent 0.5 s into the preview: preview 6.06 s → 3.9-4.4 s, the
  single create waited 5.57 s → 0.05 s, apply 6.21 s → 3.8-4.0 s (still under the lock).
- **L1:** the log field is `storage_error` (`uploads.py`, `admin/media.py`); `files_left` (a database error)
  no longer logs it. Test: `tests/unit/test_logging.py::test_a_storage_error_code_is_kept`.
- **L2:** a cell is escaped when it starts with a tab or CR, or its first non-space character is
  `= + - @ ＝ ＋ － ＠`; import strips exactly that quote (round-trip kept).
- **L3:** bulk bumps the catalogue version once, after the loop, only if an id was done.
- **L4:** the export has `staff_roles[] {role, granted_at, notifications_seen_at}` (not `granted_by`: another
  person); API.md §16 updated.
- **L6:** preview rows show at most 120 characters of `id` and `name`.
- Not changed (user decisions): L5, L7, staff MFA.

## User decisions (2026-12-25)
- L7: people searches and list reads stay unaudited (accepted).
- L5: people name search keeps the 2-letter minimum (accepted).
- Staff MFA: not now (accepted; revisit before go-live).
- Also: the `conflict.import_outdated` copy xfail is removed (content-curator added it), and the API.md §19
  table rows lost their `new:` markers (the admin's AdminApi now has those methods).
- Verified: `pytest tests/admin tests/contract tests/unit tests/integration/test_export.py
  tests/integration/test_retention.py` → 1531 passed, 9 xfailed; ruff, mypy app, check_layers clean.
