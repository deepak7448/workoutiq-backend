#!/bin/sh
# The restore drill (docs/runbooks/restore.md; before launch, then every quarter): restore a backup into an
# empty database, run scripts.after_restore (deleted accounts purged again, everyone signed out, accounts and
# staff matched to the live database), and check no deleted account and no session is left, and every account
# left has the live email, verification time, password hash, status, privacy switches, health connections and
# consents, no sign-in link the live one lacks, and the restore marker (users.restored_at).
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
trap 'exit 1' INT TERM
accounts() {
  psql "$1" -At -c 'SELECT id, email, email_verified_at, password_hash, status FROM users' \
    -c "SELECT id, 'link of', user_id FROM auth_identities" \
    -c "SELECT user_id, 'connection', platform, status, granted_types FROM connected_health_sources" \
    -c "SELECT user_id, 'consent', id, kind, version, accepted_at, withdrawn_at FROM user_consents" \
    -c 'SELECT user_id, hr_to_account, hr_to_account_changed_at, activity_to_account, activity_to_account_changed_at FROM user_settings' |
    LC_ALL=C sort
}
# Accounts in the copy whose email, verification, password hash, status or privacy switches aren't the live ones
# (or that aren't live at all), and sign-in links, health connections and consents the live database doesn't
# have like that.
differ() {
  accounts "$live" > "$live_accounts"
  accounts "$restored" | LC_ALL=C comm -23 - "$live_accounts" | wc -l
}

step "1. restore $dump ($(wc -c < "$dump") bytes)"
pg_restore --no-owner --no-privileges --exit-on-error --dbname "$restored" "$dump"
DATABASE_URL=$RESTORED_DATABASE_URL uv run alembic upgrade head  # a backup can be older than the code
step "   restored: $(count 'SELECT count(*) FROM users') accounts, $(count 'SELECT count(*) FROM deletion_log') in its deletion_log, migration $(count 'SELECT version_num FROM alembic_version'), $(differ) differ from live"
step "2. after_restore: purge the live database's deletions, sign everyone out, match accounts and staff to live"
DATABASE_URL=$RESTORED_DATABASE_URL uv run python -m scripts.after_restore
step "3. check"
left=$(count 'SELECT count(*) FROM deletion_log WHERE purged_at IS NULL')
back=$(count 'SELECT count(*) FROM users u JOIN deletion_log d ON d.user_id = u.id')
sessions=$(count 'SELECT count(*) FROM refresh_tokens')
different=$(differ)
unmarked=$(count 'SELECT count(*) FROM users WHERE restored_at IS NULL')
step "   unpurged: $left; deleted accounts still in users: $back; sessions: $sessions; accounts differing from live: $different; not marked restored: $unmarked"
if [ "$left" = 0 ] && [ "$back" = 0 ] && [ "$sessions" = 0 ] && [ "$different" = 0 ] && [ "$unmarked" = 0 ]; then step "PASS"; else step "FAIL"; exit 1; fi
