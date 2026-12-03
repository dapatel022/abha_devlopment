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
#
# One OPERATOR PERSON per run (plan WEB C4, as A7 planned; backend B6 `deactivate-operator-user`): created with a
# fictional phone and a run name, signed in ONCE through the API (its OTP read from the capture inbox — sign-in codes
# are limited to 3 per phone per 15 minutes, so the journeys share this one session, handed over in a 0600 file named
# by E2E_OPERATOR_SESSION_FILE), and ALWAYS deactivated at the end (its memberships revoked, its sessions ended — then
# its session is checked to answer 401). Its user id is read as the owner right after creation, so the deactivation
# never depends on the sign-in having worked.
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
OP_USER_ID=""; OP_SESSION_FILE="$WORK/operator-session.json"; OP_AUTH="$WORK/operator-auth.header"

# One statement as the database owner (credentials from backend/alembic/.env into PG* variables, never argv).
owner_sql() {
  local url; url="$(grep '^MIGRATION_DATABASE_URL=' "$BACKEND/alembic/.env" | head -1 | cut -d= -f2-)"
  eval "$(python3 -I -c 'import sys,urllib.parse as u;p=u.urlsplit(sys.argv[1].replace("+asyncpg",""));q=u.unquote
import shlex;print("PGUSER=%s PGPASSWORD=%s PGHOST=%s PGPORT=%s PGDATABASE=%s"%tuple(map(shlex.quote,(q(p.username or ""),q(p.password or ""),p.hostname or "",str(p.port or 5432),p.path.lstrip("/")))))' "$url")" \
    && PGUSER="$PGUSER" PGPASSWORD="$PGPASSWORD" PGHOST="$PGHOST" PGPORT="$PGPORT" PGDATABASE="$PGDATABASE" \
      psql -tA -v ON_ERROR_STOP=1 -c "$1"
}

# The run's operator person ends here, whatever happened: memberships revoked, sessions ended (B6), then its session
# must answer 401. Idempotent (the trap calls it again).
retire_operator_user() {
  [[ -n "$OP_USER_ID" ]] || return 0
  local out
  out=$(cd "$BACKEND" && env -u OPERATOR_KEY .venv/bin/python -m app.cli deactivate-operator-user \
    --user-id "$OP_USER_ID" --actor ops:web-e2e 2>&1) || { echo "deactivate-operator-user FAILED: $out" >&2; return 1; }
  echo "→ the run's operator user deactivated ($(printf '%s' "$out" | tr '\t\n' '= ' | sed 's/ $//'))"
  OP_USER_ID=""
  if [[ -f "$OP_AUTH" ]] && [[ -n "$API_PID" ]]; then
    local code; code=$(curl -s -o /dev/null -w '%{http_code}' -H @"$OP_AUTH" http://127.0.0.1:8300/api/v1/auth/me)
    echo "→ its session now answers $code"
    [[ "$code" == "401" ]] || { echo "the operator session still works after deactivation" >&2; return 1; }
  fi
  return 0
}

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
cleanup() { retire_operator_user; stop_backend; rm -rf "$WORK"; }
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

echo "== the run's operator person (one per run; deactivated at the end)"
OP_DIGITS="99$(python3 -I -c 'import secrets;print("%08d"%secrets.randbelow(10**8))')"
OP_NAME="Web E2E Operator $(python3 -I -c 'import secrets,string;print("".join(secrets.choice(string.ascii_letters) for _ in range(8)))')"
printf '%s\n%s\n' "$OP_DIGITS" "$OP_NAME" >> "$SECRETS"
(cd "$BACKEND" && env -u OPERATOR_KEY .venv/bin/python -m app.cli create-operator-user --full-name "$OP_NAME" \
  --phone "+91$OP_DIGITS" --actor ops:web-e2e >/dev/null) || { echo "create-operator-user failed" >&2; exit 1; }
OP_USER_ID="$(owner_sql "SELECT id FROM users WHERE full_name = '$OP_NAME'")"
[[ "$OP_USER_ID" =~ ^[0-9a-f-]{36}$ ]] || { echo "the run's operator user was not found as the owner" >&2; exit 1; }
printf '{"phone": "+91%s"}' "$OP_DIGITS" > "$WORK/otp-request.json"
curl -s -o "$WORK/otp.json" -H 'Content-Type: application/json' --data-binary @"$WORK/otp-request.json" \
  http://127.0.0.1:8300/api/v1/auth/otp/request
CODE=""
for _ in $(seq 1 60); do
  ROW="$(cd "$BACKEND" && env -u OPERATOR_KEY .venv/bin/python -m app.cli messages-list --to "+91$OP_DIGITS" --limit 5 \
    | awk -F'\t' '$3 == "OTP" && $6 == "DELIVERED" { print $1; exit }')"
  if [[ -n "$ROW" ]]; then
    CODE="$(cd "$BACKEND" && env -u OPERATOR_KEY .venv/bin/python -m app.cli messages-show "$ROW" | grep -oE '[0-9]{6}' | head -1)"
    break
  fi
  sleep 0.5
done
[[ -n "$CODE" ]] || { echo "no sign-in code reached the operator's phone (is the worker running?)" >&2; exit 1; }
python3 -I -c 'import json,sys;print(json.dumps({"challenge_id": json.load(open(sys.argv[1]))["challenge_id"], "code": sys.argv[2]}))' \
  "$WORK/otp.json" "$CODE" > "$WORK/otp-verify.json"
curl -s -o "$WORK/signed.json" -H 'Content-Type: application/json' --data-binary @"$WORK/otp-verify.json" \
  http://127.0.0.1:8300/api/v1/auth/otp/verify
python3 -I - "$WORK/signed.json" "$OP_SESSION_FILE" "$OP_AUTH" "$SECRETS" <<'PY' || { echo "the operator could not sign in" >&2; exit 1; }
import json, sys
signed = json.load(open(sys.argv[1]))
ops = [m["id"] for m in signed["memberships"] if m.get("role") == "OPERATOR"]
assert signed.get("session_token") and len(ops) == 1, "no single OPERATOR membership"
json.dump({"token": signed["session_token"], "expiresAt": signed["expires_at"], "membershipId": ops[0]},
          open(sys.argv[2], "w"))
open(sys.argv[3], "w").write("Authorization: Bearer %s\n" % signed["session_token"])
open(sys.argv[4], "a").write(signed["session_token"] + "\n")
PY
rm -f "$WORK/signed.json" "$WORK/otp-verify.json"
echo "→ operator user created and signed in once (its session handed to the journeys in a private file)"

echo "== building the web app"
# The operator key never reaches the build or the preview server (web review r1, SEC-8): a plugin or a define that
# printed or embedded its environment could not leak it. The built files are then checked for it (read from a here-
# string by grep -f: the key never goes on a command line).
(cd "$WEB" && env -u OPERATOR_KEY npm run build >/dev/null) || { echo "build failed" >&2; exit 1; }
if grep -rqFf <(printf '%s\n' "$OPERATOR_KEY") "$WEB/dist"; then echo "the operator key is in the built files" >&2; exit 1; fi
echo "→ the operator key is not in the built files"

echo "== Playwright journeys (installed Chrome)"
# Playwright writes an error-context page snapshot on a failure: keep it in the private folder deleted on exit.
(cd "$WEB" && E2E_SECRETS_FILE="$SECRETS" PREVIEW_LOG="$PREVIEW_LOG" PW_OUTPUT_DIR="$WORK/test-results" \
  E2E_OPERATOR_SESSION_FILE="$OP_SESSION_FILE" npx playwright test --project=main "$@")
RESULT=$?
retire_operator_user || RESULT=1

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
