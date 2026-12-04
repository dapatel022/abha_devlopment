#!/usr/bin/env bash
# Web app journeys (plan WEB A7) against the REAL API and worker on the dev database.
#
# Starts the API (127.0.0.1:8300) and the worker with the live-check settings, builds the web app, runs the Playwright
# journeys in the installed Google Chrome (the web app's own `vite preview` on 127.0.0.1:5173), then ALWAYS stops the
# API and worker by PID (DONT-DO #16) and checks the logs: no ERROR/Traceback line, and none of the run's phones, names,
# codes, links, tokens or keys in the API, worker or preview log.
#
# Usage:  OPERATOR_KEY=… scripts/verify/web-e2e.sh [--abdm] [playwright arguments, e.g. e2e/join.spec.ts]
#   (no flag)      every journey with ABDM switched OFF (the dev default): the desktop project `main` and the phone
#                  project `mobile` (e2e/mobile.spec.ts — 360×640, Slow 3G, 4× CPU slowdown; plan WEB D1).
#   --abdm         the ABDM journey only (e2e/abdm.spec.ts, plan WEB D1 Step 1): starts the FAKE ABDM gateway
#                  (backend tests/fake_abdm, 127.0.0.1:FAKE_PORT, default 8350 — NO call goes to any real ABDM host) and
#                  the API and worker with ABDM switched on against it, as scripts/verify/abdm-check.sh does. The fake's
#                  log is scanned like the others.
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

ABDM=0
if [[ "${1:-}" == "--abdm" ]]; then ABDM=1; shift; fi
FAKE_PORT="${FAKE_PORT:-8350}"; FAKE="http://127.0.0.1:$FAKE_PORT"

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BACKEND="$ROOT/backend"
WEB="$ROOT/web"
: "${OPERATOR_KEY:?OPERATOR_KEY must be set (in the environment, never as an argument)}"

PORTS=(8300 5173); [[ "$ABDM" == "1" ]] && PORTS+=("$FAKE_PORT")
for port in "${PORTS[@]}"; do
  if lsof -ti "tcp:$port" -sTCP:LISTEN >/dev/null 2>&1; then
    echo "port $port is busy: stop whatever listens there first (this script starts its own API and web server)" >&2
    exit 2
  fi
done

WORK="$(mktemp -d)"
LOGS="${LOG_DIR:-$WORK}"; mkdir -p "$LOGS"
API_LOG="$LOGS/api.log"; WORKER_LOG="$LOGS/worker.log"; PREVIEW_LOG="$LOGS/preview.log"
SECRETS="$WORK/secrets"; : > "$SECRETS"; : > "$API_LOG"; : > "$WORKER_LOG"; : > "$PREVIEW_LOG"
API_PID=""; WORKER_PID=""; FAKE_PID=""; FAKE_LOG=""
remember_secret() { printf '%s\n' "$1" >> "$SECRETS"; }
# Waits up to SECONDS for COMMAND to succeed (a deadline, never a count of tries — DONT-DO #129); stops early when the
# process PID (if given) has exited. Usage: wait_for SECONDS PID|"" COMMAND...
wait_for() {
  local seconds="$1" pid="$2"; shift 2
  local deadline=$((SECONDS + seconds))
  while (( SECONDS < deadline )); do
    "$@" && return 0
    if [[ -n "$pid" ]] && ! kill -0 "$pid" 2>/dev/null; then return 1; fi
    sleep 0.5
  done
  "$@"
}
healthy() { curl -s -o /dev/null -w '%{http_code}' "$1/health" 2>/dev/null | grep -q 200; }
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
  for pid in $API_PID $WORKER_PID $FAKE_PID; do
    kill -0 "$pid" 2>/dev/null && kill "$pid" 2>/dev/null
  done
  for pid in $API_PID $WORKER_PID $FAKE_PID; do
    for _ in $(seq 1 50); do kill -0 "$pid" 2>/dev/null || break; sleep 0.2; done
    kill -0 "$pid" 2>/dev/null && kill -9 "$pid" 2>/dev/null
    wait "$pid" 2>/dev/null
  done
  API_PID=""; WORKER_PID=""; FAKE_PID=""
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

ABDM_ENV=()
if [[ "$ABDM" == "1" ]]; then
  echo "== the FAKE ABDM gateway (127.0.0.1:$FAKE_PORT; tests/fake_abdm — no real ABDM host is ever called)"
  FAKE_LOG="$LOGS/fake.log"; : > "$FAKE_LOG"
  # A random client secret per run (0600 file, never printed), recorded for the leak scan.
  python3 -I -c 'import secrets; print(secrets.token_urlsafe(24))' > "$WORK/fake-secret"
  remember_secret "$(cat "$WORK/fake-secret")"
  (cd "$BACKEND" && exec env -u OPERATOR_KEY .venv/bin/python -m tests.fake_abdm.server --port "$FAKE_PORT" \
     --our-base-url "http://127.0.0.1:8300/abdm" --key-file "$WORK/fake-key.pem" >>"$FAKE_LOG" 2>&1) &
  FAKE_PID=$!
  wait_for 60 "$FAKE_PID" healthy "$FAKE" || { echo "the fake gateway did not start; see its log" >&2; tail -5 "$FAKE_LOG" >&2; exit 1; }
  # The API and worker verify callback tokens with the fake's TEST key (fetched from the fake: no secret), as
  # abdm-check.sh's abdm_env does.
  KEY_JSON="$(curl -s "$FAKE/_test/callback-key")"
  jfield() { python3 -I -c 'import json,sys;print(json.loads(sys.argv[1])[sys.argv[2]])' "$KEY_JSON" "$1"; }
  ABDM_ENV=(ABDM_ENABLED=true ABDM_ENVIRONMENT=sandbox ABDM_GATEWAY_BASE_URL="$FAKE" ABDM_ABHA_BASE_URL="$FAKE"
            ABDM_CLIENT_ID=fake ABDM_CLIENT_SECRET="$(cat "$WORK/fake-secret")"
            ABDM_CALLBACK_PUBLIC_BASE_URL="http://127.0.0.1:8300/abdm" ABDM_LINK_QUIET_MINUTES=0
            ABDM_CALLBACK_TOKEN_VERIFY=JWT ABDM_CALLBACK_TOKEN_ISSUER="$(jfield issuer)"
            ABDM_CALLBACK_TOKEN_AUDIENCE="$(jfield audience)" ABDM_CALLBACK_TOKEN_PUBLIC_KEYS="$(jfield public_key)"
            ABDM_BACKOFF_1022_SECONDS=5 ABDM_CONSENT_SIGNATURE_VERIFY=RS256 ABDM_TOKEN_REPLAY_STORE=DATABASE
            ABDM_CONSENT_SIGNATURE_PUBLIC_KEYS="$(jfield consent_public_key)" ABDM_DISCOVERY_POLICY=STRICT_UNLESS_DECLINED)
  echo "→ fake gateway pid $FAKE_PID healthy"
fi

echo "== starting the API (127.0.0.1:8300) and the worker against the dev database (ABDM $([[ "$ABDM" == "1" ]] && echo "ON, the fake" || echo off))"
(cd "$BACKEND" && exec env -u OPERATOR_KEY "${COMMON_ENV[@]}" ${ABDM_ENV[@]+"${ABDM_ENV[@]}"} \
  .venv/bin/uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8300 --no-access-log >>"$API_LOG" 2>&1) &
API_PID=$!
(cd "$BACKEND" && exec env -u OPERATOR_KEY "${COMMON_ENV[@]}" ${ABDM_ENV[@]+"${ABDM_ENV[@]}"} TIMER_SWEEP_SECONDS=5 \
  BILLING_SWEEP_SECONDS=5 .venv/bin/python -m app.outbox.worker >>"$WORKER_LOG" 2>&1) &
WORKER_PID=$!
wait_for 90 "$API_PID" healthy http://127.0.0.1:8300 \
  || { echo "the API is not healthy (or exited at start); see its log" >&2; tail -5 "$API_LOG" >&2; exit 1; }
kill -0 "$WORKER_PID" 2>/dev/null || { echo "the worker exited at start; see its log" >&2; tail -5 "$WORKER_LOG" >&2; exit 1; }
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
OTP_DEADLINE=$((SECONDS + 60))
while (( SECONDS < OTP_DEADLINE )); do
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
# The CLI made the OPERATOR membership PENDING (it proved nothing about the phone) and sign-in never accepts one: the
# person accepts it with their own session (POST /auth/pending-memberships/{id}/accept), as any invited person does.
OP_PENDING_ID="$(python3 -I - "$WORK/signed.json" "$OP_AUTH" "$SECRETS" <<'PY'
import json, sys
signed = json.load(open(sys.argv[1]))
assert signed.get("session_token"), "no session"
open(sys.argv[2], "w").write("Authorization: Bearer %s\n" % signed["session_token"])
open(sys.argv[3], "a").write(signed["session_token"] + "\n")
pending = [m["id"] for m in signed.get("pending_memberships", []) if m.get("role") == "OPERATOR"]
print(pending[0] if len(pending) == 1 else "")
PY
)" || { echo "the operator could not sign in" >&2; exit 1; }
[[ "$OP_PENDING_ID" =~ ^[0-9a-f-]{36}$ ]] || { echo "the run's operator membership is not pending as expected" >&2; exit 1; }
ACCEPT_CODE=$(curl -s -o "$WORK/accepted.json" -w '%{http_code}' -X POST -H @"$OP_AUTH" \
  "http://127.0.0.1:8300/api/v1/auth/pending-memberships/$OP_PENDING_ID/accept")
[[ "$ACCEPT_CODE" == "200" ]] || { echo "accepting the operator membership answered $ACCEPT_CODE" >&2; exit 1; }
python3 -I - "$WORK/signed.json" "$WORK/accepted.json" "$OP_SESSION_FILE" <<'PY' || { echo "the operator membership was not accepted" >&2; exit 1; }
import json, sys
signed, accepted = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
assert accepted.get("role") == "OPERATOR" and accepted.get("id"), "no OPERATOR membership after accepting"
json.dump({"token": signed["session_token"], "expiresAt": signed["expires_at"], "membershipId": accepted["id"]},
          open(sys.argv[3], "w"))
PY
rm -f "$WORK/signed.json" "$WORK/otp-verify.json" "$WORK/accepted.json"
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
if [[ "$ABDM" == "1" ]]; then
  PW_ARGS=(--project=main); [[ $# -gt 0 ]] && PW_ARGS+=("$@") || PW_ARGS+=(e2e/abdm.spec.ts)
  PW_ENV=(E2E_FAKE_ABDM="$FAKE")
else
  PW_ARGS=(--project=main --project=mobile "$@"); PW_ENV=()
fi
(cd "$WEB" && env ${PW_ENV[@]+"${PW_ENV[@]}"} E2E_SECRETS_FILE="$SECRETS" PREVIEW_LOG="$PREVIEW_LOG" \
  PW_OUTPUT_DIR="$WORK/test-results" E2E_OPERATOR_SESSION_FILE="$OP_SESSION_FILE" npx playwright test "${PW_ARGS[@]}")
RESULT=$?
retire_operator_user || RESULT=1

echo
stop_backend; echo "API and worker$([[ "$ABDM" == "1" ]] && echo " and the fake gateway") stopped"
for port in "${PORTS[@]}"; do
  for pid in $(lsof -ti "tcp:$port" -sTCP:LISTEN 2>/dev/null); do
    echo "a process still listens on $port (pid $pid)" >&2; RESULT=1
  done
done

LOGS_CHECKED=("$API_LOG" "$WORKER_LOG"); [[ -n "$FAKE_LOG" ]] && LOGS_CHECKED+=("$FAKE_LOG")
ERRORS=$(cat "${LOGS_CHECKED[@]}" | grep -cE '\bERROR\b|Traceback')
echo "$ERRORS ERROR lines (api.log, worker.log$([[ -n "$FAKE_LOG" ]] && echo ", fake.log"))"
[[ "$ERRORS" == "0" ]] || { grep -nE '\bERROR\b|Traceback' "${LOGS_CHECKED[@]}" | cut -c1-200 | head -20 >&2; RESULT=1; }

# A scan of nothing proves nothing: the journeys must have recorded their phones, names, codes and tokens.
if [[ "$(grep -c . "$SECRETS")" == "0" ]]; then echo "no run secrets were recorded — the leak scan would be empty" >&2; RESULT=1; fi
# The scan reads the secrets from the 0600 file (never from a command line — web review r1, SEC-7) and also looks for
# every token shape of the network, the patient session (onps_) and webhook secrets (whsec_) included (SEC-6).
SCAN_OUT=$("$ROOT/scripts/verify/web-leak-scan.sh" "$SECRETS" "$API_LOG" "$WORKER_LOG" "$PREVIEW_LOG" ${FAKE_LOG:+"$FAKE_LOG"} 2>&1)
SCAN_STATUS=$?
printf '%s\n' "$SCAN_OUT" | sed '$d' >&2
echo "$(printf '%s\n' "$SCAN_OUT" | tail -1) in api.log, worker.log, preview.log$([[ -n "$FAKE_LOG" ]] && echo ", fake.log") ($(grep -c . "$SECRETS") run secrets checked; $(cat "$API_LOG" "$WORKER_LOG" | wc -l | tr -d ' ') API+worker log lines)"
[[ "$SCAN_STATUS" == "0" ]] || RESULT=1

MODE=""; [[ "$ABDM" == "1" ]] && MODE=" (--abdm)"
if [[ "$RESULT" == "0" ]]; then echo "WEB E2E PASSED$MODE"; else echo "WEB E2E FAILED$MODE"; fi
exit "$RESULT"
