#!/usr/bin/env bash
# Everything the phone app needs, in one terminal: photo storage, API (port 8010), background worker, email worker.
# Emails, with their 6-digit codes, are printed here; the rest goes to build/local.log. Ctrl+C stops all four.
set -euo pipefail
cd "$(dirname "$0")/.."

for port in 8010 9000; do
  if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then
    echo "Port $port is already in use. Is this already running in another terminal?"
    exit 1
  fi
done

# The local placeholder settings; .env still gives the database and the rest.
set -a
eval "$(grep -E '^(S3_[A-Z_]+|CACHE_REDIS_URL)=' .env.example)"
set +a

stop() {
  trap - EXIT INT TERM HUP
  echo "Stopping…"
  kill $(jobs -p) 2>/dev/null || true
  wait || true
}
trap stop EXIT
trap 'exit 0' INT TERM HUP

mkdir -p build
log=build/local.log
: >"$log"

MINIO_ROOT_USER=$S3_ACCESS_KEY_ID MINIO_ROOT_PASSWORD=$S3_SECRET_ACCESS_KEY \
  minio server .minio-data --address 127.0.0.1:9000 --console-address 127.0.0.1:9001 >>"$log" 2>&1 &
uv run uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8010 --no-access-log >>"$log" 2>&1 &
uv run arq app.worker.main.WorkerSettings >>"$log" 2>&1 &
uv run arq app.worker.main.EmailWorkerSettings &

if curl -sf --retry 30 --retry-delay 1 --retry-all-errors -o /dev/null http://127.0.0.1:8010/readyz 2>/dev/null; then
  echo "READY. Your 6-digit codes appear in this window. Press Ctrl+C to stop."
else
  echo "The server didn't start. The reason is in $PWD/$log"
  exit 1
fi

wait -n || true
echo "One of the four stopped. The reason is above or in $PWD/$log"
exit 1
