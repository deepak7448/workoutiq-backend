# Runbook: restoring the database without bringing back deleted accounts, old sessions, old passwords or old staff rights

**When:** any restore of the PostgreSQL database (DECISIONS D-9: daily backups with point-in-time recovery kept
14 days, weekly dumps 30 days), and the **restore drill** before launch and every quarter. **Why:** a restored
copy is the database as it was at the backup's time:

- an account deleted after the backup is back. The person asked for it to be erased (DPDP), so it must be
  erased again before the API serves traffic;
- the sessions of that time are back: a refresh token stolen or signed out since would work again;
- passwords, statuses and staff rights are as they were: a password changed since (perhaps because it leaked),
  an account suspended since, or a staff role removed since would be undone (user decisions 2026-12-12: a
  restore signs everyone out; every account takes its email, verification, password hash, status and
  Google/Apple sign-in links from the live database, and staff their role, before traffic).

`deletion_log` (DATA_MODEL §15) is the list of deletions: one row per closed account (user id and dates, no
personal data). It is never purged, so the live database's copy lists every deletion. A restored backup has only
the deletions up to its own date, which is why the live list is read first when the live database can still be
read.

One script does all of it: `scripts/after_restore.py`, in the restored copy:

1. reads the live database's deletion list and staff roles (when given), closes every listed account still in
   the copy (status `deleted`, purge queued again) and later purges them at once (rows, files, Redis keys)
   with the normal purge code;
2. ends every session (deletes all refresh tokens: everyone signs in again, phone and admin), committed on its
   own first, so it holds even if a later step fails;
3. gives **every** account of the copy its live email, email verification time, password hash and status (read
   from the live database 1,000 accounts at a time; changed emails go through a placeholder first, so two
   accounts that swapped emails don't collide), removes the Google/Apple sign-in links the live database no
   longer has (links made since aren't added: those people link again), and each staff account its live role (a role removed since is removed, a changed
   one changed). Accounts that signed up after the backup aren't in the copy and aren't added: they sign up
   again (say so in the user notice). Staff made staff on the live database after the backup are counted, not
   granted: grant them again in the admin if still wanted. Without a live database nothing can be compared: it
   prints the copy's staff accounts (id, role, status) to check by hand against the audit log and your own
   staff list, and passwords and suspensions are as they were at the backup's time (write that in the
   incident record; ask anyone who changed a password since, or whose account was suspended since, to be
   handled again by support).

It prints counts and staff account ids only, and is safe to run again.

## On AWS (staging and prod)

Names below are for prod (`workoutiq-prod`); use `workoutiq-staging` for the drill. The AWS CLI runs with an
admin login, region `ap-south-1`.

1. **Stop traffic and jobs**, so no one signs in to a restored account:
   ```sh
   for s in api worker email-worker video-worker; do
     aws ecs update-service --cluster workoutiq-prod --service $s --desired-count 0 >/dev/null; done
   ```
   Access tokens live 15 minutes: keep the API stopped at least that long after the last request before step 4
   (a restore takes longer anyway), so no token from before the restore is still good when it comes back.
2. **Restore.** Point-in-time (the usual case) makes a new instance; give it the old one's name afterwards so
   the endpoint (and every secret) stays the same:
   ```sh
   aws rds restore-db-instance-to-point-in-time --source-db-instance-identifier workoutiq-prod \
     --target-db-instance-identifier workoutiq-prod-restored --restore-time 2026-12-20T03:00:00Z \
     --db-subnet-group-name workoutiq-prod --vpc-security-group-ids <the db security group> \
     --db-parameter-group-name workoutiq-prod --no-publicly-accessible --multi-az --manage-master-user-password
   aws rds wait db-instance-available --db-instance-identifier workoutiq-prod-restored
   aws rds modify-db-instance --db-instance-identifier workoutiq-prod --new-db-instance-identifier workoutiq-prod-old --apply-immediately
   aws rds modify-db-instance --db-instance-identifier workoutiq-prod-restored --new-db-instance-identifier workoutiq-prod --apply-immediately
   ```
   (For the drill, keep the restored instance under its own name and skip the renames.) The connections check
   the server's certificate and name (`verify-full`); if one fails with a name mismatch right after a rename,
   reboot that instance once so RDS reissues its certificate. A **weekly dump** is the second line, when the
   instance and its automated backups are both gone: create an empty database, then
   `pg_restore --no-owner --no-privileges --exit-on-error` the dump into it as `workoutiq_owner`, and run
   `python -m scripts.db_roles grant`.

   **Then tell OpenTofu.** Its state still points at the old instance (now `workoutiq-prod-old`), and the next
   apply would rename it back. In `infra/envs/prod`:
   ```sh
   tofu state rm module.workoutiq.aws_db_instance.main
   tofu import module.workoutiq.aws_db_instance.main workoutiq-prod
   tofu plan          # expect only settings to put back on the restored instance (backup window, tags, …)
   ```
   (The RDS admin password: `--manage-master-user-password` gives the restored instance its own secret in
   Secrets Manager, which `tofu import` picks up; the roles task reads it from there.)
3. **Re-apply the deletions, sign everyone out, match staff to live:** a one-off task from the migration task
   definition (the revision the last deploy registered: `aws ecs describe-services --cluster workoutiq-prod
   --services api` shows the deploy's revision number; use the same number of `workoutiq-prod-migrate`). If the
   old instance can still be read (bad data, not a lost server), give its endpoint as `LIVE_DATABASE_HOST`
   (same login and database; no password in the overrides). After a point-in-time restore to the moment of
   failure, leave it out.
   ```sh
   aws ecs run-task --cluster workoutiq-prod --task-definition workoutiq-prod-migrate:<revision> --launch-type FARGATE \
     --network-configuration "$(aws ecs describe-services --cluster workoutiq-prod --services worker \
        --query 'services[0].networkConfiguration' --output json)" \
     --overrides '{"containerOverrides":[{"name":"migrate","command":["python","-m","scripts.after_restore"],
        "environment":[{"name":"LIVE_DATABASE_HOST","value":"workoutiq-prod-old.xxxx.ap-south-1.rds.amazonaws.com"}]}]}'
   ```
   Its log (`/ecs/workoutiq-prod/migrate`) has the lines `after_restore: N sessions ended`, `N accounts took
   their live email, verification, password or status`, `N Google/Apple sign-in links removed`, the staff role changes (or, without a live database, the staff list
   to check) and ends with `after_restore: N purged, 0 failed`. If
   some failed, run it again; the nightly purge also retries them. Without a live database, check the printed
   staff list against the audit log (admin → Audit, or the last export of it) and your staff list **before
   step 4**; fix any difference in the restored copy first.
4. **Start the services again** (desired counts: api as in `infra/envs/prod`, the others 1), then check
   `https://<api host>/readyz`.
5. **Record** in the incident record: the restore (time restored to, which backup), the number of accounts
   re-purged (not their ids), the number of sessions ended (everyone signed out: say so in the user notice if
   one goes out), the number of accounts that took their live email, verification, password or status and of sign-in
   links removed, the staff changes
   applied or the result of the by-hand check, the staff accounts not in the
   copy and whether they were granted again, and any gap (a dump older than the live list could not be
   compared). Delete `workoutiq-prod-old` once you are sure (it is a full copy of everyone's data).

A storage restore isn't needed for a database restore: photos and exports of accounts purged since are already
gone from the bucket, and old versions expire after 30 days.

## Locally (the drill)

`scripts/restore_drill.sh` restores a dump into an empty database, runs `scripts.after_restore` against the
live one, and checks that no listed account and no session is left, and that every account left in the copy
has the live email, verification time, password hash and status and no sign-in link the live one lacks. `scripts/backup.sh` reads every dump back in full
(`pg_restore --file=/dev/null`). `scripts/backup.sh` takes the connection
from libpq's variables (never a URL on its command line):

```sh
PGHOST=localhost PGUSER=workoutiq PGDATABASE=workoutiq PGPASSWORD=… scripts/backup.sh build/drill.dump
# ... on the live database: delete some accounts (DELETE /v1/me), change a password, suspend an account ...
createdb workoutiq_restored
LIVE_DATABASE_URL=$DATABASE_URL RESTORED_DATABASE_URL=postgresql+asyncpg://…/workoutiq_restored \
  scripts/restore_drill.sh build/drill.dump          # ends with PASS
dropdb workoutiq_restored
```

The drill logs are in the BUILD_PLAN phase 11 status.
