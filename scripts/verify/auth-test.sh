#!/bin/bash
# ============================================================================
# AUTH VERIFICATION — 6-Test Matrix
# ============================================================================
# Usage: ./scripts/verify/auth-test.sh <host-port> <s2s-key> <endpoint-path> [org-id]
#
# Runs 6 auth tests against a service endpoint:
#   1. Valid S2S key → expect 200 (or 2xx)
#   2. Invalid S2S key → expect 401 or 403
#   3. No auth at all → expect 401 or 403
#   4. Wrong organization → expect 403 or empty result
#   5. Valid S2S + list endpoint → expect items array (not error)
#   6. Endpoint reachable through Kong → expect same status as direct
#
# Exit codes:
#   0 = all tests passed
#   1 = one or more tests failed
#
# Examples:
#   ./scripts/verify/auth-test.sh 8002 <service-api-key> /api/v1/patients/
#   ./scripts/verify/auth-test.sh 8008 <service-api-key> /api/v1/triage/queue
#   ./scripts/verify/auth-test.sh 8006 <service-api-key> /api/v1/appointments/ 00000000-0000-0000-0000-000000000000
# ============================================================================

set -euo pipefail

PORT="${1:-}"
S2S_KEY="${2:-}"
ENDPOINT="${3:-}"
ORG_ID="${4:-00000000-0000-0000-0000-000000000000}"
USER_ID="00000000-0000-0000-0000-000000000001"
WRONG_ORG="00000000-0000-0000-0000-000000000099"
KONG_PORT=8080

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

if [[ -z "$PORT" ]] || [[ -z "$S2S_KEY" ]] || [[ -z "$ENDPOINT" ]]; then
    echo "Usage: $0 <host-port> <s2s-key> <endpoint-path> [org-id]"
    echo ""
    echo "Examples:"
    echo "  $0 8002 <service-api-key> /api/v1/patients/"
    echo "  $0 8008 <service-api-key> /api/v1/triage/queue"
    echo ""
    echo "S2S Keys (from memory):"
    echo "  Patient:     <service-api-key>"
    echo "  Visit:       <service-api-key>"
    echo "  Assessment:  <service-api-key>"
    echo "  Notification: <service-api-key>"
    echo "  Provider:    <service-api-key>"
    echo "  Scheduling:  <service-api-key>"
    echo "  Org:         <service-api-key>"
    exit 1
fi

echo ""
echo -e "${BOLD}══════════════════════════════════════════════════${NC}"
echo -e "${BOLD}  AUTH TEST MATRIX — Port $PORT${NC}"
echo -e "${BOLD}  Endpoint: $ENDPOINT${NC}"
echo -e "${BOLD}  Org: $ORG_ID${NC}"
echo -e "${BOLD}══════════════════════════════════════════════════${NC}"

BASE_URL="http://localhost:${PORT}${ENDPOINT}"

# ── TEST 1: Valid S2S key → expect 2xx ───────────────────────────────────────
echo ""
echo -e "${CYAN}[1/6] Valid S2S Key${NC}"

HTTP_CODE=$(curl -sL -o /tmp/auth_test_1.json -w "%{http_code}" \
    --connect-timeout 5 --max-time 10 \
    -H "X-Service-API-Key: $S2S_KEY" \
    -H "X-Organization-ID: $ORG_ID" \
    -H "X-User-ID: $USER_ID" \
    -H "X-User-Roles: SUPER_ADMIN" \
    "$BASE_URL" 2>/dev/null || echo "000")

if [[ "$HTTP_CODE" =~ ^2[0-9][0-9]$ ]]; then
    pass "Valid S2S key → HTTP $HTTP_CODE"
    BODY_PREVIEW=$(cat /tmp/auth_test_1.json 2>/dev/null | python3 -c "
import sys, json
try:
    d = json.load(sys.stdin)
    if isinstance(d, list):
        print(f'Array with {len(d)} items')
    elif isinstance(d, dict):
        if 'items' in d:
            print(f'Paginated: {len(d[\"items\"])} items, total={d.get(\"total\", \"?\")}')
        else:
            keys = list(d.keys())[:5]
            print(f'Object with keys: {keys}')
    else:
        print(str(d)[:100])
except:
    print('(non-JSON response)')
" 2>/dev/null || echo "(could not parse)")
    info "Response: $BODY_PREVIEW"
elif [[ "$HTTP_CODE" == "000" ]]; then
    fail "Service unreachable at $BASE_URL"
else
    fail "Valid S2S key → HTTP $HTTP_CODE (expected 2xx)"
    info "Response: $(cat /tmp/auth_test_1.json 2>/dev/null | head -c 200)"
fi

# ── TEST 2: Invalid S2S key → expect 401 or 403 ────────────────────────────
echo ""
echo -e "${CYAN}[2/6] Invalid S2S Key${NC}"

HTTP_CODE=$(curl -sL -o /tmp/auth_test_2.json -w "%{http_code}" \
    --connect-timeout 5 --max-time 10 \
    -H "X-Service-API-Key: totally-wrong-key-that-should-fail" \
    -H "X-Organization-ID: $ORG_ID" \
    -H "X-User-ID: $USER_ID" \
    "$BASE_URL" 2>/dev/null || echo "000")

if [[ "$HTTP_CODE" == "401" ]] || [[ "$HTTP_CODE" == "403" ]]; then
    pass "Invalid S2S key → HTTP $HTTP_CODE (correctly rejected)"
elif [[ "$HTTP_CODE" =~ ^2[0-9][0-9]$ ]]; then
    fail "Invalid S2S key → HTTP $HTTP_CODE (ACCEPTED! Auth is broken)"
    echo -e "  ${RED}  CRITICAL: Endpoint accepts ANY API key${NC}"
else
    # Not 2xx, but not a rejection either — so this check did NOT establish that
    # the bad key was refused. Reporting it as INFO made a service that answered
    # 307 to everything look like it was rejecting bad credentials.
    fail "Invalid S2S key → HTTP $HTTP_CODE (rejection NOT confirmed)"
fi

# ── TEST 3: No auth at all → expect 401 or 403 ─────────────────────────────
echo ""
echo -e "${CYAN}[3/6] No Auth Headers${NC}"

HTTP_CODE=$(curl -sL -o /tmp/auth_test_3.json -w "%{http_code}" \
    --connect-timeout 5 --max-time 10 \
    "$BASE_URL" 2>/dev/null || echo "000")

if [[ "$HTTP_CODE" == "401" ]] || [[ "$HTTP_CODE" == "403" ]]; then
    pass "No auth → HTTP $HTTP_CODE (correctly rejected)"
elif [[ "$HTTP_CODE" =~ ^2[0-9][0-9]$ ]]; then
    fail "No auth → HTTP $HTTP_CODE (ACCEPTED! Endpoint has no auth)"
    echo -e "  ${RED}  CRITICAL: Endpoint accessible without authentication${NC}"
    echo -e "  ${RED}  Fix: Add auth dependency to endpoint${NC}"
elif [[ "$HTTP_CODE" == "404" ]]; then
    fail "No auth → HTTP 404 (endpoint not found, may need different path)"
elif [[ "$HTTP_CODE" == "405" ]]; then
    info "No auth → HTTP 405 (method not allowed — try with POST?)"
else
    # Same reasoning as test 2: anything other than 401/403 leaves the
    # no-auth rejection unproven, so it cannot be reported as a quiet INFO.
    fail "No auth → HTTP $HTTP_CODE (rejection NOT confirmed)"
fi

# ── TEST 4: Wrong organization → expect 403 or empty ───────────────────────
echo ""
echo -e "${CYAN}[4/6] Wrong Organization ID${NC}"

HTTP_CODE=$(curl -sL -o /tmp/auth_test_4.json -w "%{http_code}" \
    --connect-timeout 5 --max-time 10 \
    -H "X-Service-API-Key: $S2S_KEY" \
    -H "X-Organization-ID: $WRONG_ORG" \
    -H "X-User-ID: $USER_ID" \
    -H "X-User-Roles: SUPER_ADMIN" \
    "$BASE_URL" 2>/dev/null || echo "000")

if [[ "$HTTP_CODE" == "403" ]]; then
    pass "Wrong org → HTTP 403 (correctly denied)"
elif [[ "$HTTP_CODE" =~ ^2[0-9][0-9]$ ]]; then
    # Check if response is empty (which is acceptable for multi-tenancy)
    ITEM_COUNT=$(cat /tmp/auth_test_4.json 2>/dev/null | python3 -c "
import sys, json
try:
    d = json.load(sys.stdin)
    if isinstance(d, list):
        print(len(d))
    elif isinstance(d, dict) and 'items' in d:
        print(len(d['items']))
    elif isinstance(d, dict) and 'total' in d:
        print(d['total'])
    else:
        print(-1)
except:
    print(-1)
" 2>/dev/null || echo "-1")

    if [[ "$ITEM_COUNT" == "0" ]]; then
        pass "Wrong org → HTTP $HTTP_CODE with 0 items (multi-tenancy working)"
    elif [[ "$ITEM_COUNT" == "-1" ]]; then
        info "Wrong org → HTTP $HTTP_CODE (could not parse item count)"
    else
        fail "Wrong org → HTTP $HTTP_CODE with $ITEM_COUNT items (DATA LEAKAGE!)"
        echo -e "  ${RED}  CRITICAL: Cross-organization data visible — HIPAA violation${NC}"
        echo -e "  ${RED}  Fix: Add organization_id filter to database query${NC}"
    fi
else
    info "Wrong org → HTTP $HTTP_CODE"
fi

# ── TEST 5: Response structure check ────────────────────────────────────────
echo ""
echo -e "${CYAN}[5/6] Response Structure${NC}"

if [[ -f /tmp/auth_test_1.json ]]; then
    STRUCTURE=$(cat /tmp/auth_test_1.json 2>/dev/null | python3 -c "
import sys, json
try:
    d = json.load(sys.stdin)
    if isinstance(d, list):
        print('array')
    elif isinstance(d, dict):
        if 'items' in d:
            has_total = 'total' in d
            has_limit = 'limit' in d
            has_offset = 'offset' in d
            if has_total and has_limit:
                print('paginated_standard')
            elif has_total:
                print('paginated_partial')
            else:
                print('paginated_no_meta')
        elif 'detail' in d:
            print('error')
        else:
            print('object')
    else:
        print('unknown')
except:
    print('parse_error')
" 2>/dev/null || echo "parse_error")

    case "$STRUCTURE" in
        paginated_standard)
            pass "List endpoint uses standard pagination (items, total, limit, offset)"
            ;;
        paginated_partial|paginated_no_meta)
            info "Pagination present but missing some fields (total/limit/offset)"
            ;;
        array)
            info "Returns raw array (no pagination wrapper)"
            ;;
        object)
            pass "Returns single object (detail endpoint)"
            ;;
        error)
            info "Response is an error object"
            ;;
        *)
            info "Response structure: $STRUCTURE"
            ;;
    esac
fi

# ── TEST 6: Reachable through Kong ──────────────────────────────────────────
echo ""
echo -e "${CYAN}[6/6] Kong Gateway Routing${NC}"

KONG_CODE=$(curl -sL -o /tmp/auth_test_6.json -w "%{http_code}" \
    --connect-timeout 5 --max-time 10 \
    -H "X-Service-API-Key: $S2S_KEY" \
    -H "X-Organization-ID: $ORG_ID" \
    -H "X-User-ID: $USER_ID" \
    -H "X-User-Roles: SUPER_ADMIN" \
    "http://localhost:${KONG_PORT}${ENDPOINT}" 2>/dev/null || echo "000")

if [[ "$KONG_CODE" == "000" ]]; then
    info "Kong not reachable at port $KONG_PORT (may not be running)"
elif [[ "$KONG_CODE" =~ ^2[0-9][0-9]$ ]]; then
    pass "Through Kong → HTTP $KONG_CODE (route works)"
elif [[ "$KONG_CODE" == "404" ]]; then
    fail "Through Kong → HTTP 404 (route missing in kong.yml)"
    echo -e "  ${RED}  Direct access works (HTTP $(cat /tmp/auth_test_1.json 2>/dev/null | wc -c | tr -d ' ') bytes) but Kong returns 404${NC}"
    echo -e "  ${RED}  Fix: Add route for $ENDPOINT in api-gateway/kong.yml${NC}"
elif [[ "$KONG_CODE" == "401" ]] || [[ "$KONG_CODE" == "403" ]]; then
    fail "Through Kong → HTTP $KONG_CODE (Kong rejecting auth headers)"
    echo -e "  ${RED}  Direct access works but Kong strips or rejects auth${NC}"
else
    info "Through Kong → HTTP $KONG_CODE (direct was $HTTP_CODE)"
fi

# ── SUMMARY ──────────────────────────────────────────────────────────────────
echo ""
echo -e "${BOLD}──────────────────────────────────────────────────${NC}"
# VACUITY-GUARD: CHECKS_RUN — "no failures" and "nothing was checked" are the
#                same value of FAIL_COUNT. Every defect this repo filed under
#                "reported success over nothing" reached production through a
#                line exactly like the one below.
CHECKS_RUN=$(( PASS_COUNT + FAIL_COUNT ))
if [[ $CHECKS_RUN -eq 0 ]]; then
    echo "RESULT: INCONCLUSIVE — zero checks ran. Nothing was verified; this is"
    echo "not a pass. Check the arguments and that the target is reachable."
    exit 2
fi

if [[ $FAIL_COUNT -eq 0 ]]; then
    echo -e "${BOLD}RESULT: ${GREEN}PASS${NC} (${PASS_COUNT} passed, ${FAIL_COUNT} failed)"
    exit 0
else
    echo -e "${BOLD}RESULT: ${RED}FAIL${NC} (${PASS_COUNT} passed, ${FAIL_COUNT} failed)"
    exit 1
fi
