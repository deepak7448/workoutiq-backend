# Runbook: restoring the database without bringing deleted accounts back

**When:** any restore of the PostgreSQL database from a backup or dump (DECISIONS D-9: daily backups kept 14
days, weekly dumps 30 days). **Why:** an account deleted after the backup was taken is back in the restored copy.
The person asked for it to be erased (DPDP), so it must be erased again before the API serves traffic.

`deletion_log` (DATA_MODEL §15) is the list: one row per closed account (user id and dates, no personal data). It
is never purged, so the live database's copy lists every deletion. Restored backups have only the deletions
up to their own date, which is why the list is taken from the **live** database first.

Run every command from `workoutiq-backend/` with the production environment loaded. `$LIVE_URL` and
`$RESTORED_URL` are plain `postgresql://` URLs (no `+asyncpg`) from the secret store, never typed into a file.

## 1. Before the restore: save the list

If the live database can still be read (a bad migration or bad data, not a lost server):

```sh
psql "$LIVE_URL" -c "\copy (SELECT user_id, requested_at FROM deletion_log) TO 'deletions.csv' CSV"
```

`deletions.csv` holds user ids only; keep it on the operator's machine and delete it at step 5.

If the live database is gone, point-in-time recovery replays up to the failure and already includes every
deletion: skip to step 3 with an empty list. A restore from an older dump can only re-apply what that dump's own
`deletion_log` holds; record that gap in the incident notes.

## 2. Restore

Restore as the host documents it (phase 11), with the API and workers **stopped** so no one signs in to a
restored account.

## 3. Close every listed account again (one transaction)

```sh
psql "$RESTORED_URL" -v ON_ERROR_STOP=1 <<'SQL'
BEGIN;
CREATE TEMP TABLE saved (user_id uuid, requested_at timestamptz);
\copy saved FROM 'deletions.csv' CSV
INSERT INTO deletion_log (user_id, requested_at)
    SELECT user_id, requested_at FROM saved
    ON CONFLICT (user_id) DO NOTHING;
-- Every listed account still in this copy is purged again.
UPDATE deletion_log SET purged_at = NULL
    WHERE user_id IN (SELECT id FROM users);
UPDATE users SET status = 'deleted', deleted_at = coalesce(deleted_at, now())
    WHERE id IN (SELECT user_id FROM deletion_log);
DELETE FROM refresh_tokens WHERE user_id IN (SELECT user_id FROM deletion_log);
COMMIT;
SQL
```

(Without a saved list, skip the `CREATE TEMP TABLE`, `\copy` and `INSERT` lines.) A listed account that isn't in
this copy gets an unpurged row too; its purge finds nothing and only marks it purged. From here sign-in and every
token of those accounts are refused, exactly as right after `DELETE /v1/me`. No deletion notice is sent again (it
goes only when the API closes an account).

## 4. Start the services, then purge

Start the API and workers. The nightly `purge_expired` re-runs unpurged accounts first (up to 100 a night, those
requested over an hour ago; one that fails is retried the next night without stopping the others). To purge now
instead, queue the jobs:

```sh
uv run python - <<'PY'
import asyncio

from arq import create_pool
from sqlalchemy import text

from app.core.config import get_settings
from app.db.session import create_engine
from app.worker.main import REDIS_SETTINGS


async def main() -> None:
    engine = create_engine(get_settings().database_url)
    async with engine.connect() as conn:
        ids = (await conn.execute(text("SELECT user_id FROM deletion_log WHERE purged_at IS NULL"))).scalars()
        queue = await create_pool(REDIS_SETTINGS)
        for user_id in ids:
            await queue.enqueue_job("purge_account", str(user_id), _job_id=f"purge_account:{user_id}")
        await queue.aclose()
    await engine.dispose()


asyncio.run(main())
PY
```

## 5. Check and clean up

```sh
psql "$RESTORED_URL" -c "SELECT count(*) FROM deletion_log WHERE purged_at IS NULL"   # 0 when done
psql "$RESTORED_URL" -c "SELECT count(*) FROM users u JOIN deletion_log d ON d.user_id = u.id"   # 0
rm deletions.csv
```

Files: `purge_account` also deletes `users/{id}/` and `exports/{id}/` in the bucket, so objects that came back
with a storage restore go too. Note the restore, the number of accounts re-purged (not their ids) and any gap in
the incident record.
