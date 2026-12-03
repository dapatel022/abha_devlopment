#!/usr/bin/env bash
# Web app journeys (plan WEB A7) against the REAL API and worker on the dev database.
#
# Starts the API (127.0.0.1:8300) and the worker with the live-check settings, builds the web app, runs the Playwright
# journeys in the installed Google Chrome (the web app's own `vite preview` on 127.0.0.1:5173), then ALWAYS stops the
# API and worker by PID (DONT-DO #16) and checks the logs: no ERROR/Traceback line, and none of the run's phones, names,
# codes, links, tokens or keys in the API, worker or preview log.
#
# Usage:  OPERATOR_KEY=… scripts/verify/web-e2e.sh [playwright arguments, e.g. e2e/join.spec.ts]
#   OPERATOR_KEY   an operator API key (backend: python -m app.cli create-operator-key …) — read from the environment
#                  only; never pass it as an argument. The API and worker do not receive it.
#   LOG_DIR        keep api.log, worker.log and preview.log there (default: a private temporary folder, deleted)
# Reads nothing else; the API, worker and CLI read backend/.env themselves; owner SQL reads backend/alembic/.env.
set -uo pipefail
umask 077

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BACKEND="$ROOT/backend"
WEB="$ROOT/web"
: "${OPERATOR_KEY:?OPERATOR_KEY must be set (in the environment, never as an argument)}"

for port in 8300 5173; do
  if lsof -ti "tcp:$port" -sTCP:LISTEN >/dev/null 2>&1; then
    echo "port $port is busy: stop whatever listens there first (this script starts its own API and web server)" >&2
    exit 2
  fi
done

WORK="$(mktemp -d)"
LOGS="${LOG_DIR:-$WORK}"; mkdir -p "$LOGS"
API_LOG="$LOGS/api.log"; WORKER_LOG="$LOGS/worker.log"; PREVIEW_LOG="$LOGS/preview.log"
SECRETS="$WORK/secrets"; : > "$SECRETS"; : > "$API_LOG"; : > "$WORKER_LOG"; : > "$PREVIEW_LOG"
API_PID=""; WORKER_PID=""

stop_backend() {
  for pid in $API_PID $WORKER_PID; do
    kill -0 "$pid" 2>/dev/null && kill "$pid" 2>/dev/null
  done
  for pid in $API_PID $WORKER_PID; do
    for _ in $(seq 1 50); do kill -0 "$pid" 2>/dev/null || break; sleep 0.2; done
    kill -0 "$pid" 2>/dev/null && kill -9 "$pid" 2>/dev/null
    wait "$pid" 2>/dev/null
  done
  API_PID=""; WORKER_PID=""
  return 0
}
cleanup() { stop_backend; rm -rf "$WORK"; }
trap cleanup EXIT

# Live-check settings (backend/README.md "Test"): short critical escalation, per-phone order and app-text ceilings,
# fast timer and billing sweeps, the billing identity, and links that open on THIS web server's origin.
COMMON_ENV=(
  PUBLIC_WEB_BASE_URL=http://127.0.0.1:5173
  CRITICAL_ESCALATE_AFTER_MINUTES=0.5 ORDERS_PER_PHONE_PER_DAY=4 APP_TEXTS_PER_PHONE_PER_DAY=6
  BILLING_PER_ORDER_FEE_ALLOWED=true "NETWORK_LEGAL_NAME=Order Network – TEST ONLY" NETWORK_GSTIN=29AAACN1234Q1Z6
  NETWORK_STATE=KA "NETWORK_ADDRESS=1 Test Road, Bengaluru 560034" "NETWORK_SUPPORT_PHONE=080 4000 1234"
  NETWORK_SUPPORT_EMAIL=billing@example.org
)

echo "== starting the API (127.0.0.1:8300) and the worker against the dev database"
(cd "$BACKEND" && exec env -u OPERATOR_KEY "${COMMON_ENV[@]}" \
  .venv/bin/uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8300 --no-access-log >>"$API_LOG" 2>&1) &
API_PID=$!
(cd "$BACKEND" && exec env -u OPERATOR_KEY "${COMMON_ENV[@]}" TIMER_SWEEP_SECONDS=5 BILLING_SWEEP_SECONDS=5 \
  .venv/bin/python -m app.outbox.worker >>"$WORKER_LOG" 2>&1) &
WORKER_PID=$!
for _ in $(seq 1 120); do
  curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8300/health 2>/dev/null | grep -q 200 && break
  kill -0 "$API_PID" 2>/dev/null || { echo "the API exited at start; see its log" >&2; tail -5 "$API_LOG" >&2; exit 1; }
  sleep 0.5
done
curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8300/health | grep -q 200 || { echo "API not healthy" >&2; exit 1; }
echo "→ API pid $API_PID healthy; worker pid $WORKER_PID"

echo "== catalogue and pincode seeds (idempotent CLI, as catalogue-check.sh)"
(cd "$BACKEND" && env -u OPERATOR_KEY .venv/bin/python -m app.cli load-catalogue --actor ops:web-e2e >/dev/null \
  && env -u OPERATOR_KEY .venv/bin/python -m app.cli load-pincodes --actor ops:web-e2e >/dev/null) \
  || { echo "seed load failed" >&2; exit 1; }

echo "== building the web app"
# The operator key never reaches the build or the preview server (web review r1, SEC-8): a plugin or a define that
# printed or embedded its environment could not leak it. The built files are then checked for it (read from a here-
# string by grep -f: the key never goes on a command line).
(cd "$WEB" && env -u OPERATOR_KEY npm run build >/dev/null) || { echo "build failed" >&2; exit 1; }
if grep -rqFf <(printf '%s\n' "$OPERATOR_KEY") "$WEB/dist"; then echo "the operator key is in the built files" >&2; exit 1; fi
echo "→ the operator key is not in the built files"

echo "== Playwright journeys (installed Chrome)"
# Playwright writes an error-context page snapshot on a failure: keep it in the private folder deleted on exit.
(cd "$WEB" && E2E_SECRETS_FILE="$SECRETS" PREVIEW_LOG="$PREVIEW_LOG" PW_OUTPUT_DIR="$WORK/test-results" npx playwright test --project=main "$@")
RESULT=$?

echo
stop_backend; echo "API and worker stopped"
for pid in $(lsof -ti tcp:8300 -sTCP:LISTEN 2>/dev/null) $(lsof -ti tcp:5173 -sTCP:LISTEN 2>/dev/null); do
  echo "a process still listens on 8300/5173 (pid $pid)" >&2; RESULT=1
done

ERRORS=$(cat "$API_LOG" "$WORKER_LOG" | grep -cE '\bERROR\b|Traceback')
echo "$ERRORS ERROR lines (api.log, worker.log)"
[[ "$ERRORS" == "0" ]] || { grep -nE '\bERROR\b|Traceback' "$API_LOG" "$WORKER_LOG" | cut -c1-200 | head -20 >&2; RESULT=1; }

# A scan of nothing proves nothing: the journeys must have recorded their phones, names, codes and tokens.
if [[ "$(grep -c . "$SECRETS")" == "0" ]]; then echo "no run secrets were recorded — the leak scan would be empty" >&2; RESULT=1; fi
# The scan reads the secrets from the 0600 file (never from a command line — web review r1, SEC-7) and also looks for
# every token shape of the network, the patient session (onps_) and webhook secrets (whsec_) included (SEC-6).
SCAN_OUT=$("$ROOT/scripts/verify/web-leak-scan.sh" "$SECRETS" "$API_LOG" "$WORKER_LOG" "$PREVIEW_LOG" 2>&1)
SCAN_STATUS=$?
printf '%s\n' "$SCAN_OUT" | sed '$d' >&2
echo "$(printf '%s\n' "$SCAN_OUT" | tail -1) in api.log, worker.log, preview.log ($(grep -c . "$SECRETS") run secrets checked; $(cat "$API_LOG" "$WORKER_LOG" | wc -l | tr -d ' ') API+worker log lines)"
[[ "$SCAN_STATUS" == "0" ]] || RESULT=1

if [[ "$RESULT" == "0" ]]; then echo "WEB E2E PASSED"; else echo "WEB E2E FAILED"; fi
exit "$RESULT"
