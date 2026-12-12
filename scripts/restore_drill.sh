#!/bin/sh
# The restore drill (docs/runbooks/restore.md; before launch, then every quarter): restore a backup into an
# empty database, run scripts.after_restore (deleted accounts purged again, everyone signed out, accounts and
# staff matched to the live database), and check no deleted account and no session is left, and every account
# left has the live email, verification time, password hash, status and no sign-in link the live one lacks.
#   LIVE_DATABASE_URL=... RESTORED_DATABASE_URL=... scripts/restore_drill.sh path/to/backup.dump
# URLs in the app's form (postgresql+asyncpg://…); the restored database exists and is empty. The purge uses
# the normal settings (REDIS_URL, S3_*).
set -eu
dump=$1
libpq() { printf '%s' "$1" | sed 's/+asyncpg//; s/ssl=/sslmode=/'; }
restored=$(libpq "$RESTORED_DATABASE_URL")
live=$(libpq "$LIVE_DATABASE_URL")
count() { psql "$restored" -Atc "$1"; }
step() { echo "$(date -u +%H:%M:%SZ) $*"; }
live_accounts=$(mktemp)
trap 'rm -f "$live_accounts"' EXIT
accounts() {
  psql "$1" -At -c 'SELECT id, email, email_verified_at, password_hash, status FROM users' \
    -c "SELECT id, 'link of', user_id FROM auth_identities" | LC_ALL=C sort
}
# Accounts in the copy whose email, verification, password hash or status isn't the live one (or that aren't
# live at all), and sign-in links the live database doesn't have.
differ() {
  accounts "$live" > "$live_accounts"
  accounts "$restored" | LC_ALL=C comm -23 - "$live_accounts" | wc -l
}

step "1. restore $dump ($(wc -c < "$dump") bytes)"
pg_restore --no-owner --no-privileges --exit-on-error --dbname "$restored" "$dump"
step "   restored: $(count 'SELECT count(*) FROM users') accounts, $(count 'SELECT count(*) FROM deletion_log') in its deletion_log, migration $(count 'SELECT version_num FROM alembic_version'), $(differ) differ from live"
step "2. after_restore: purge the live database's deletions, sign everyone out, match accounts and staff to live"
DATABASE_URL=$RESTORED_DATABASE_URL uv run python -m scripts.after_restore
step "3. check"
left=$(count 'SELECT count(*) FROM deletion_log WHERE purged_at IS NULL')
back=$(count 'SELECT count(*) FROM users u JOIN deletion_log d ON d.user_id = u.id')
sessions=$(count 'SELECT count(*) FROM refresh_tokens')
different=$(differ)
step "   unpurged: $left; deleted accounts still in users: $back; sessions: $sessions; accounts differing from live: $different"
if [ "$left" = 0 ] && [ "$back" = 0 ] && [ "$sessions" = 0 ] && [ "$different" = 0 ]; then step "PASS"; else step "FAIL"; exit 1; fi
