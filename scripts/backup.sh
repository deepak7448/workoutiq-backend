#!/bin/sh
# The weekly logical backup (BUILD_PLAN phase 11, DECISIONS D-9): pg_dump in custom format (compressed), next
# to the managed database's own daily backups and point-in-time recovery.
#   scripts/backup.sh                 # to s3://$BACKUP_BUCKET/weekly/ (the scheduled task; the bucket is
#                                     # encrypted and keeps a dump 30 days)
#   scripts/backup.sh path/to/file    # to a local file (the restore drill)
# The connection comes from libpq's own variables, never the command line (where `ps` would show the
# password): PGHOST, PGDATABASE, PGUSER (on AWS `workoutiq_backup`, which can only read), PGPASSWORD, and
# PGSSLMODE=verify-full with PGSSLROOTCERT (the RDS CA bundle in the image).
# Every dump is read back in full (`pg_restore --file=/dev/null` reads every block, data included): one it
# can't read to the end is no backup, and the task fails (a failed backup task alarms by email, and so does a
# week without the "backup: saved" line: infra/modules/workoutiq).
set -euo pipefail

if [ $# -eq 1 ]; then
    pg_dump --format=custom --file "$1"
    pg_restore --file=/dev/null "$1"
    echo "backup: saved $1, $(wc -c < "$1") bytes (pg_restore read all of it)"
    exit 0
fi

name="workoutiq-$(date -u +%Y-%m-%dT%H%MZ).dump"
incoming="s3://$BACKUP_BUCKET/incoming/$name"
# --expected-size lets the CLI pick part sizes for a stream up to 100 GB.
pg_dump --format=custom | aws s3 cp - "$incoming" --expected-size 100000000000
aws s3 cp "$incoming" - | pg_restore --file=/dev/null
# Only a dump that read back lands in weekly/; the bucket empties incoming/ after a day.
aws s3 mv "$incoming" "s3://$BACKUP_BUCKET/weekly/$name"
echo "backup: saved s3://$BACKUP_BUCKET/weekly/$name (pg_restore read all of it)"
