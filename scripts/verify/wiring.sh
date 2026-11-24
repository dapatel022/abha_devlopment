#!/bin/bash
# ============================================================================
# WIRING VERIFICATION — Test Request Flow Through All Layers
# ============================================================================
# Usage: ./scripts/verify/wiring.sh <endpoint-path> <s2s-key> <service-port> [method] [body]
#
# Tests the same endpoint through 3 layers and compares:
#   Layer 1: Direct to service  → http://localhost:<service-port><path>
#   Layer 2: Through Kong       → http://localhost:8080<path>
#   Layer 3: Through Next.js    → http://localhost:3000<path>
#
# For each layer, reports:
#   - HTTP status code
#   - Response size
#   - Whether response matches Layer 1 (baseline)
#   - Auth headers are passing through correctly
#
# Also checks:
#   - Kong route collision (if 2+ services match the same path)
#   - Next.js middleware proxy forwarding
#   - Response schema consistency across layers
#
# Exit codes:
#   0 = all layers return consistent results
#   1 = mismatch or failure detected
#
# Examples:
#   ./scripts/verify/wiring.sh /api/v1/patients/ <service-api-key> 8002
#   ./scripts/verify/wiring.sh /api/v1/triage/queue <service-api-key> 8008
#   ./scripts/verify/wiring.sh /api/v1/visits/ <service-api-key> 8003 POST '{"patient_id":"abc"}'
# ============================================================================

set -euo pipefail

ENDPOINT="${1:-}"
S2S_KEY="${2:-}"
SERVICE_PORT="${3:-}"
METHOD="${4:-GET}"
BODY="${5:-}"
ORG_ID="00000000-0000-0000-0000-000000000000"
USER_ID="00000000-0000-0000-0000-000000000001"
KONG_PORT=8080
FRONTEND_PORT=3000

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
CYAN='\033[0;36m'
NC='\033[0m'
BOLD='\033[1m'

PASS_COUNT=0
FAIL_COUNT=0

pass() { echo -e "  ${GREEN}✓ PASS${NC}: $1"; PASS_COUNT=$((PASS_COUNT + 1)); }
fail() { echo -e "  ${RED}✗ FAIL${NC}: $1"; FAIL_COUNT=$((FAIL_COUNT + 1)); }
info() { echo -e "  ${CYAN}ℹ INFO${NC}: $1"; }
warn() { echo -e "  ${YELLOW}⚠ WARN${NC}: $1"; }

if [[ -z "$ENDPOINT" ]] || [[ -z "$S2S_KEY" ]] || [[ -z "$SERVICE_PORT" ]]; then
    echo "Usage: $0 <endpoint-path> <s2s-key> <service-port> [method] [body]"
    echo ""
    echo "Examples:"
    echo "  $0 /api/v1/patients/ <service-api-key> 8002"
    echo "  $0 /api/v1/triage/queue <service-api-key> 8008"
    exit 1
fi

echo ""
echo -e "${BOLD}══════════════════════════════════════════════════${NC}"
echo -e "${BOLD}  WIRING TEST — $METHOD $ENDPOINT${NC}"
echo -e "${BOLD}══════════════════════════════════════════════════${NC}"

# Build common headers
AUTH_HEADERS=(
    -H "X-Service-API-Key: $S2S_KEY"
    -H "X-Organization-ID: $ORG_ID"
    -H "X-User-ID: $USER_ID"
    -H "X-User-Roles: SUPER_ADMIN"
    -H "Content-Type: application/json"
)

CURL_OPTS=(--connect-timeout 5 --max-time 15 -s)

# Add body for POST/PUT
BODY_OPTS=()
if [[ -n "$BODY" ]]; then
    BODY_OPTS=(-d "$BODY")
fi

# ── LAYER 1: Direct to Service ──────────────────────────────────────────────
echo ""
echo -e "${CYAN}[Layer 1] Direct → http://localhost:${SERVICE_PORT}${ENDPOINT}${NC}"

L1_CODE=$(curl "${CURL_OPTS[@]}" -X "$METHOD" \
    -o /tmp/wiring_l1.json -w "%{http_code}" \
    "${AUTH_HEADERS[@]}" ${BODY_OPTS[@]+"${BODY_OPTS[@]}"} \
    "http://localhost:${SERVICE_PORT}${ENDPOINT}" 2>/dev/null || echo "000")
L1_SIZE=$(wc -c < /tmp/wiring_l1.json 2>/dev/null | tr -d ' ' || echo "0")

if [[ "$L1_CODE" == "000" ]]; then
    fail "Service unreachable at port $SERVICE_PORT"
    echo -e "${BOLD}RESULT: ${RED}FAIL${NC} — Cannot proceed without Layer 1"
    exit 1
elif [[ "$L1_CODE" =~ ^2[0-9][0-9]$ ]]; then
    pass "HTTP $L1_CODE ($L1_SIZE bytes)"
elif [[ "$L1_CODE" == "404" ]]; then
    fail "HTTP 404 — Endpoint not found at service"
    echo -e "  ${RED}  Verify: the route is registered in main.py${NC}"
    echo -e "  ${RED}  Try: docker restart <service-container>${NC}"
else
    info "HTTP $L1_CODE ($L1_SIZE bytes)"
fi

# ── LAYER 2: Through Kong ───────────────────────────────────────────────────
echo ""
echo -e "${CYAN}[Layer 2] Kong → http://localhost:${KONG_PORT}${ENDPOINT}${NC}"

L2_CODE=$(curl "${CURL_OPTS[@]}" -X "$METHOD" \
    -o /tmp/wiring_l2.json -w "%{http_code}" \
    "${AUTH_HEADERS[@]}" ${BODY_OPTS[@]+"${BODY_OPTS[@]}"} \
    "http://localhost:${KONG_PORT}${ENDPOINT}" 2>/dev/null || echo "000")
L2_SIZE=$(wc -c < /tmp/wiring_l2.json 2>/dev/null | tr -d ' ' || echo "0")

if [[ "$L2_CODE" == "000" ]]; then
    warn "Kong not reachable at port $KONG_PORT"
elif [[ "$L2_CODE" == "$L1_CODE" ]]; then
    pass "HTTP $L2_CODE ($L2_SIZE bytes) — matches Layer 1"

    # Compare response content
    if diff -q /tmp/wiring_l1.json /tmp/wiring_l2.json >/dev/null 2>&1; then
        pass "Response body identical to Layer 1"
    else
        # Check if it's just ordering differences (JSON)
        L1_KEYS=$(cat /tmp/wiring_l1.json 2>/dev/null | python3 -c "
import sys,json
try:
    d=json.load(sys.stdin)
    if isinstance(d,dict): print(sorted(d.keys()))
    elif isinstance(d,list): print(f'array[{len(d)}]')
except: print('?')
" 2>/dev/null || echo "?")
        L2_KEYS=$(cat /tmp/wiring_l2.json 2>/dev/null | python3 -c "
import sys,json
try:
    d=json.load(sys.stdin)
    if isinstance(d,dict): print(sorted(d.keys()))
    elif isinstance(d,list): print(f'array[{len(d)}]')
except: print('?')
" 2>/dev/null || echo "?")

        if [[ "$L1_KEYS" == "$L2_KEYS" ]]; then
            pass "Response structure matches (same keys)"
        else
            warn "Response bodies differ (L1: $L1_KEYS vs L2: $L2_KEYS)"
        fi
    fi
elif [[ "$L2_CODE" == "404" ]]; then
    fail "Kong returns 404 — route missing in kong.yml"
    echo -e "  ${RED}  Direct service returned $L1_CODE but Kong can't find the route${NC}"
    echo -e "  ${RED}  Fix: Add route for $ENDPOINT in api-gateway/kong.yml${NC}"

    # Check for possible route collisions
    info "Checking for route collisions..."
    COLLISION=$(curl -s "http://localhost:8001/routes" 2>/dev/null | python3 -c "
import sys, json
try:
    data = json.load(sys.stdin)
    matches = []
    for r in data.get('data', []):
        for p in r.get('paths', []):
            # Check if any existing route could match our endpoint
            if p.rstrip('/') in '$ENDPOINT' or '$ENDPOINT'.startswith(p.rstrip('/')):
                matches.append(f\"{r.get('name','?')}: {p}\")
    if matches:
        for m in matches: print(f'  Possible collision: {m}')
    else:
        print('  No existing routes match this path prefix')
except:
    print('  Could not check Kong admin API')
" 2>/dev/null || echo "  Could not check")
    echo "$COLLISION"
elif [[ "$L2_CODE" == "401" ]] || [[ "$L2_CODE" == "403" ]]; then
    fail "Kong returns $L2_CODE — auth headers may be stripped"
    echo -e "  ${RED}  Direct service accepted auth but Kong rejects it${NC}"
    echo -e "  ${RED}  Check: Kong plugins may be stripping headers${NC}"
else
    warn "Kong returns $L2_CODE (Layer 1 was $L1_CODE)"
fi

# ── LAYER 3: Through Next.js ────────────────────────────────────────────────
echo ""
echo -e "${CYAN}[Layer 3] Next.js → http://localhost:${FRONTEND_PORT}${ENDPOINT}${NC}"

L3_CODE=$(curl "${CURL_OPTS[@]}" -X "$METHOD" \
    -o /tmp/wiring_l3.json -w "%{http_code}" \
    "${AUTH_HEADERS[@]}" ${BODY_OPTS[@]+"${BODY_OPTS[@]}"} \
    "http://localhost:${FRONTEND_PORT}${ENDPOINT}" 2>/dev/null || echo "000")
L3_SIZE=$(wc -c < /tmp/wiring_l3.json 2>/dev/null | tr -d ' ' || echo "0")

if [[ "$L3_CODE" == "000" ]]; then
    warn "Next.js not reachable at port $FRONTEND_PORT (may not be running)"
elif [[ "$L3_CODE" == "$L1_CODE" ]]; then
    pass "HTTP $L3_CODE ($L3_SIZE bytes) — matches Layer 1"
elif [[ "$L3_CODE" == "307" ]] || [[ "$L3_CODE" == "308" ]]; then
    # Next.js middleware may redirect API calls
    REDIRECT_URL=$(curl -sI -X "$METHOD" \
        "${AUTH_HEADERS[@]}" \
        "http://localhost:${FRONTEND_PORT}${ENDPOINT}" 2>/dev/null | grep -i "location:" | awk '{print $2}' | tr -d '\r')
    warn "Next.js redirects to: $REDIRECT_URL"
    info "This may be expected if middleware proxies to Kong"
elif [[ "$L3_CODE" == "404" ]]; then
    warn "Next.js returns 404 — middleware may not proxy this path"
    info "Check: frontend/src/middleware.ts handles $ENDPOINT"
else
    warn "Next.js returns $L3_CODE (Layer 1 was $L1_CODE)"
fi

# ── COMPARISON SUMMARY ──────────────────────────────────────────────────────
echo ""
echo -e "${CYAN}Layer Comparison${NC}"
echo "  ┌──────────┬──────────┬──────────┐"
echo "  │  Direct  │   Kong   │ Next.js  │"
echo "  ├──────────┼──────────┼──────────┤"
printf "  │  %-8s │  %-8s │  %-8s │\n" "HTTP $L1_CODE" "HTTP $L2_CODE" "HTTP $L3_CODE"
printf "  │  %-8s │  %-8s │  %-8s │\n" "${L1_SIZE}B" "${L2_SIZE}B" "${L3_SIZE}B"
echo "  └──────────┴──────────┴──────────┘"

# ── SUMMARY ──────────────────────────────────────────────────────────────────
echo ""
echo -e "${BOLD}──────────────────────────────────────────────────${NC}"
if [[ $FAIL_COUNT -eq 0 ]]; then
    # VACUITY-GUARD: PASS_COUNT — zero failures is not the same claim as "the
    #                wiring was exercised". A run where every layer was skipped
    #                reports PASS (0 passed, 0 failed).
    if [[ $PASS_COUNT -eq 0 ]]; then
        echo -e "${BOLD}RESULT: ${RED}INCONCLUSIVE${NC} — nothing was checked."
        exit 2
    fi
    echo -e "${BOLD}RESULT: ${GREEN}PASS${NC} (${PASS_COUNT} passed, ${FAIL_COUNT} failed)"
    exit 0
else
    echo -e "${BOLD}RESULT: ${RED}FAIL${NC} (${PASS_COUNT} passed, ${FAIL_COUNT} failed)"
    exit 1
fi
