#!/bin/bash
# ============================================================================
# VISUAL / UI VALIDATION — Pattern 2: Active Evaluation
# ============================================================================
# Usage: ./scripts/verify/visual-check.sh [page-path] [--all]
#
# Implements Anthropic's "Active Evaluation" pattern:
# "Have evaluators interact with running applications rather than
#  scoring static outputs."
#
# This script fetches RENDERED HTML from Next.js pages and checks for
# problems that curl-based API testing CANNOT catch:
#   1. Debug/diagnostic output visible to users
#   2. Raw JSON data rendered in components
#   3. Wrong-phase component imports
#   4. Broken empty states (showing raw data instead of user-friendly message)
#   5. Console.log/debug statements in production code
#   6. Case-sensitive enum mismatches (lowercase vs UPPERCASE)
#   7. Hardcoded test data or mock data
#   8. Missing error boundaries
#   9. Accessibility issues (missing labels, roles)
#   10. Auth tokens or secrets leaked in rendered HTML
#
# THIS SCRIPT EXISTS because 5 bugs passed API-level review but were
# immediately visible in the browser (2026-03-24 session).
#
# Flags:
#   --all     Check all major pages (nurse, doctor, visits, patients, admin)
#   --strict  Treat warnings as failures (exit 1 on any warning)
#
# Examples:
#   ./scripts/verify/visual-check.sh /nurse
#   ./scripts/verify/visual-check.sh /visits
#   ./scripts/verify/visual-check.sh --all
# ============================================================================

set -euo pipefail

PAGE_PATH="${1:-}"
CHECK_ALL=false
STRICT=false

for arg in "$@"; do
    case "$arg" in
        --all) CHECK_ALL=true ;;
        --strict) STRICT=true ;;
    esac
done

FRONTEND_PORT=3000
FRONTEND_DIR="${EHR_ROOT:-$HOME/Documents/APP/online-clinic}/frontend"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
CYAN='\033[0;36m'
MAGENTA='\033[0;35m'
NC='\033[0m'
BOLD='\033[1m'

PASS_COUNT=0
FAIL_COUNT=0
WARN_COUNT=0

pass() { echo -e "  ${GREEN}✓ PASS${NC}: $1"; PASS_COUNT=$((PASS_COUNT + 1)); }
fail() { echo -e "  ${RED}✗ FAIL${NC}: $1"; FAIL_COUNT=$((FAIL_COUNT + 1)); }
warn() { echo -e "  ${YELLOW}⚠ WARN${NC}: $1"; WARN_COUNT=$((WARN_COUNT + 1)); if [[ "$STRICT" == "true" ]]; then FAIL_COUNT=$((FAIL_COUNT + 1)); fi; }
info() { echo -e "  ${CYAN}ℹ INFO${NC}: $1"; }

if [[ -z "$PAGE_PATH" ]] && [[ "$CHECK_ALL" == "false" ]]; then
    echo "Usage: $0 <page-path> [--strict]"
    echo "       $0 --all [--strict]"
    echo ""
    echo "Examples:"
    echo "  $0 /nurse               # Check nurse dashboard"
    echo "  $0 /visits              # Check visit board"
    echo "  $0 /patients            # Check patient list"
    echo "  $0 --all                # Check all major pages"
    echo "  $0 --all --strict       # All pages, warnings = failures"
    exit 1
fi

# Build page list
if [[ "$CHECK_ALL" == "true" ]]; then
    PAGES=("/nurse" "/visits" "/patients" "/doctor" "/admin" "/scheduling" "/medications" "/labs" "/care-plans")
else
    PAGES=("$PAGE_PATH")
fi

echo ""
echo -e "${BOLD}══════════════════════════════════════════════════${NC}"
echo -e "${BOLD}  VISUAL / UI VALIDATION${NC}"
echo -e "${BOLD}══════════════════════════════════════════════════${NC}"

# ── PRE-CHECK: Frontend running? ────────────────────────────────────────────
FRONTEND_CODE=$(curl -s -o /dev/null -w "%{http_code}" --max-time 5 "http://localhost:${FRONTEND_PORT}/" 2>/dev/null || echo "000")
if [[ "$FRONTEND_CODE" == "000" ]]; then
    fail "Frontend not running on port $FRONTEND_PORT"
    echo -e "${BOLD}RESULT: ${RED}FAIL${NC} — Cannot perform visual checks without frontend"
    exit 1
fi

# ── SOURCE CODE CHECKS (don't need rendered HTML) ──────────────────────────
echo ""
echo -e "${CYAN}[1] Source Code Scan (all pages)${NC}"

# Check 1.1: Debug output in production code
DEBUG_HITS=$(grep -rn "DEBUG:\|Raw data:\|Auth debug:\|Query status:" \
    "$FRONTEND_DIR/src/app/" --include="*.tsx" \
    2>/dev/null | grep -v "__tests__\|\.test\.\|node_modules" | wc -l | tr -d ' ' || true)
if [[ "$DEBUG_HITS" == "0" ]]; then
    pass "No DEBUG/diagnostic text in page components"
else
    fail "Found $DEBUG_HITS debug/diagnostic strings in pages"
    grep -rn "DEBUG:\|Raw data:\|Auth debug:\|Query status:" \
        "$FRONTEND_DIR/src/app/" --include="*.tsx" \
        2>/dev/null | grep -v "__tests__\|\.test\.\|node_modules" | head -5 | while read -r line; do
        echo -e "    ${RED}$line${NC}"
    done
fi

# Check 1.2: Console.log in production components (not tests)
CONSOLE_HITS=$(grep -rn "console\.log\|console\.debug\|console\.warn" \
    "$FRONTEND_DIR/src/app/" "$FRONTEND_DIR/src/modules/" --include="*.tsx" --include="*.ts" \
    2>/dev/null | grep -v "__tests__\|\.test\.\|node_modules\|\.d\.ts" | wc -l | tr -d ' ' || true)
if [[ "$CONSOLE_HITS" == "0" ]]; then
    pass "No console.log/debug/warn in production code"
else
    warn "Found $CONSOLE_HITS console statements in production code"
fi

# Check 1.3: Lowercase enum values that should be UPPERCASE
LOWERCASE_ENUMS=$(grep -rn "'checked_in'\|'in_progress'\|'completed'\|'cancelled'\|'pending'" \
    "$FRONTEND_DIR/src/" --include="*.ts" --include="*.tsx" \
    2>/dev/null | grep -v "__tests__\|\.test\.\|node_modules\|\.d\.ts\|type\|interface\|//\|enum" | wc -l | tr -d ' ' || true)
if [[ "$LOWERCASE_ENUMS" == "0" ]]; then
    pass "No lowercase status enums (backend requires UPPERCASE)"
else
    warn "Found $LOWERCASE_ENUMS lowercase status values (backend needs UPPERCASE)"
    grep -rn "'checked_in'\|'in_progress'\|'completed'\|'cancelled'\|'pending'" \
        "$FRONTEND_DIR/src/" --include="*.ts" --include="*.tsx" \
        2>/dev/null | grep -v "__tests__\|\.test\.\|node_modules\|\.d\.ts\|type\|interface\|//\|enum" | head -5 | while read -r line; do
        echo -e "    ${YELLOW}$line${NC}"
    done
fi

# Check 1.4: Auth tokens or secrets in source code
SECRET_HITS=$(grep -rn "secret-key-dev\|AUTH_SECRET_KEY\|Bearer eyJ\|accessToken.*=.*'" \
    "$FRONTEND_DIR/src/app/" "$FRONTEND_DIR/src/modules/" --include="*.tsx" \
    2>/dev/null | grep -v "__tests__\|\.test\.\|node_modules\|\.env\|constants" | wc -l | tr -d ' ' || true)
if [[ "$SECRET_HITS" == "0" ]]; then
    pass "No hardcoded tokens or secrets in page/module code"
else
    fail "Found $SECRET_HITS potential secret/token leaks"
    grep -rn "secret-key-dev\|AUTH_SECRET_KEY\|Bearer eyJ" \
        "$FRONTEND_DIR/src/app/" "$FRONTEND_DIR/src/modules/" --include="*.tsx" \
        2>/dev/null | grep -v "__tests__\|\.test\.\|node_modules\|\.env\|constants" | head -3 | while read -r line; do
        echo -e "    ${RED}$line${NC}"
    done
fi

# Check 1.5: Mock data in production pages
MOCK_HITS=$(grep -rn "MOCK_\|mockData\|mock-data\|hardcoded.*patient\|fake.*data" \
    "$FRONTEND_DIR/src/app/(dashboard)/" --include="*.tsx" \
    2>/dev/null | grep -v "__tests__\|\.test\.\|node_modules" | wc -l | tr -d ' ' || true)
if [[ "$MOCK_HITS" == "0" ]]; then
    pass "No mock/hardcoded data references in dashboard pages"
else
    warn "Found $MOCK_HITS mock/hardcoded data references"
fi

# ── PHASE SCOPE CHECK ──────────────────────────────────────────────────────
echo ""
echo -e "${CYAN}[2] Phase Scope Validation${NC}"

# Define which imports are wrong for which pages
# NOTE: parallel indexed arrays, NOT `declare -A`. macOS ships bash 3.2, which
# has no associative arrays -- `declare -A` fails with "invalid option" and,
# under `set -e`, killed every check below this point. Keep it POSIX-ish.
PHASE_PAGES=(
    # Phase 1 pages should NOT import Phase 3+ components
    "visits/page.tsx"
    "scheduling"
    "patients/page.tsx"
    # Phase 2 pages should NOT import Phase 4+ components
    "nurse/page.tsx"
)
PHASE_PATTERNS=(
    "DiagnosisPanel\|DifferentialPanel\|SOAPNote\|CarePlan\|PrescriptionForm"
    "DiagnosisPanel\|DifferentialPanel\|SOAPNote\|CarePlan"
    "DiagnosisPanel\|DifferentialPanel\|SOAPNote\|CarePlan"
    "PrescriptionForm\|LabOrderForm\|CarePlanCreator\|DiagnosisPanel"
)

PHASE_ISSUES=0
for _i in "${!PHASE_PAGES[@]}"; do
    page_pattern="${PHASE_PAGES[$_i]}"
    BAD_IMPORTS="${PHASE_PATTERNS[$_i]}"
    HITS=$(grep -rn "$BAD_IMPORTS" "$FRONTEND_DIR/src/app/(dashboard)/$page_pattern" 2>/dev/null | grep "^.*import" | wc -l | tr -d ' ' || true)
    if [[ "$HITS" -gt 0 ]]; then
        fail "Phase violation: $page_pattern imports wrong-phase components"
        grep -rn "$BAD_IMPORTS" "$FRONTEND_DIR/src/app/(dashboard)/$page_pattern" 2>/dev/null | grep "import" | head -3 | while read -r line; do
            echo -e "    ${RED}$line${NC}"
        done
        PHASE_ISSUES=$((PHASE_ISSUES + 1))
    fi
done
if [[ $PHASE_ISSUES -eq 0 ]]; then
    pass "All pages import only phase-appropriate components"
fi

# ── PER-PAGE RENDERED HTML CHECKS ──────────────────────────────────────────
for page in "${PAGES[@]}"; do
    echo ""
    echo -e "${CYAN}[3] Rendered Page: ${MAGENTA}${page}${NC}"

    # Fetch the rendered HTML
    HTML=$(curl -s --max-time 10 -L \
        -H "Cookie: sAccessToken=placeholder" \
        "http://localhost:${FRONTEND_PORT}${page}" 2>/dev/null || echo "FETCH_FAILED")

    if [[ "$HTML" == "FETCH_FAILED" ]] || [[ -z "$HTML" ]]; then
        warn "Could not fetch $page (may require auth)"
        continue
    fi

    HTML_SIZE=${#HTML}
    info "Fetched $page ($HTML_SIZE bytes)"

    # Check 3.1: Page actually returned HTML (not JSON error)
    if echo "$HTML" | grep -q "<!DOCTYPE\|<html\|<div\|<main"; then
        pass "Returns HTML content"
    else
        warn "Response may not be HTML (no DOCTYPE/html/div tags found)"
    fi

    # Check 3.2: No raw JSON in rendered output
    JSON_IN_HTML=$(echo "$HTML" | grep -c '"items":\[{\|"patient_id":\|"organization_id":\|"visit_type":' || true); JSON_IN_HTML=${JSON_IN_HTML:-0}
    if [[ "$JSON_IN_HTML" == "0" ]]; then
        pass "No raw JSON visible in rendered HTML"
    else
        fail "Raw JSON data visible in rendered page ($JSON_IN_HTML occurrences)"
    fi

    # Check 3.3: No auth tokens in rendered HTML
    TOKEN_IN_HTML=$(echo "$HTML" | grep -c 'eyJ[A-Za-z0-9_-]\{20,\}\|secret-key-dev\|AUTH_SECRET' || true); TOKEN_IN_HTML=${TOKEN_IN_HTML:-0}
    if [[ "$TOKEN_IN_HTML" == "0" ]]; then
        pass "No auth tokens/secrets in rendered HTML"
    else
        fail "Auth tokens or secrets visible in rendered HTML ($TOKEN_IN_HTML occurrences)"
    fi

    # Check 3.4: No "undefined" or "null" visible as text content
    UNDEFINED_HITS=$(echo "$HTML" | grep -c '>undefined<\|>null<\|>NaN<' || true); UNDEFINED_HITS=${UNDEFINED_HITS:-0}
    if [[ "$UNDEFINED_HITS" == "0" ]]; then
        pass "No 'undefined'/'null'/'NaN' rendered as visible text"
    else
        warn "'undefined', 'null', or 'NaN' rendered as visible text ($UNDEFINED_HITS occurrences)"
    fi

    # Check 3.5: No error stack traces in rendered output
    STACKTRACE=$(echo "$HTML" | grep -c 'at .* (.*\.tsx\|at .* (.*\.ts\|Error:.*\n.*at ' || true); STACKTRACE=${STACKTRACE:-0}
    if [[ "$STACKTRACE" == "0" ]]; then
        pass "No error stack traces in rendered HTML"
    else
        fail "Error stack traces visible to users ($STACKTRACE occurrences)"
    fi

    # Check 3.6: Basic accessibility — buttons have text, images have alt
    EMPTY_BUTTONS=$(echo "$HTML" | grep -c '<button[^>]*></button>\|<button[^>]*> *</button>' || true); EMPTY_BUTTONS=${EMPTY_BUTTONS:-0}
    if [[ "$EMPTY_BUTTONS" == "0" ]]; then
        pass "No empty buttons (accessibility)"
    else
        warn "$EMPTY_BUTTONS empty buttons found (missing accessible text)"
    fi
done

# ── EMPTY STATE AUDIT ──────────────────────────────────────────────────────
echo ""
echo -e "${CYAN}[4] Empty State Audit${NC}"

# Check that components handle empty states with user-friendly messages
EMPTY_STATE_FILES=$(grep -rl "No.*found\|No.*available\|empty\|no results\|no data\|no items" \
    "$FRONTEND_DIR/src/modules/" "$FRONTEND_DIR/src/app/(dashboard)/" --include="*.tsx" \
    2>/dev/null | grep -v "__tests__\|\.test\.\|node_modules" | wc -l | tr -d ' ' || true)

info "$EMPTY_STATE_FILES components have empty state handling"

# Check for BAD empty states (showing raw data)
BAD_EMPTY=$(grep -rn "JSON.stringify\|toString()\|\.json()" \
    "$FRONTEND_DIR/src/app/(dashboard)/" --include="*.tsx" \
    2>/dev/null | grep -v "__tests__\|\.test\.\|node_modules\|console\|api\|fetch" | wc -l | tr -d ' ' || true)
if [[ "$BAD_EMPTY" == "0" ]]; then
    pass "No raw JSON.stringify in page rendering"
else
    warn "$BAD_EMPTY uses of JSON.stringify in page code (may show raw data to users)"
fi

# ── SUMMARY ──────────────────────────────────────────────────────────────────
echo ""
echo -e "${BOLD}──────────────────────────────────────────────────${NC}"
# VACUITY-GUARD: CHECKS_RUN — "no failures" and "nothing was checked" are the
#                same value of FAIL_COUNT. Every defect this repo filed under
#                "reported success over nothing" reached production through a
#                line exactly like the one below.
CHECKS_RUN=$(( PASS_COUNT + FAIL_COUNT + WARN_COUNT ))
if [[ $CHECKS_RUN -eq 0 ]]; then
    echo "RESULT: INCONCLUSIVE — zero checks ran. Nothing was verified; this is"
    echo "not a pass. Check the arguments and that the target is reachable."
    exit 2
fi

if [[ $FAIL_COUNT -eq 0 ]]; then
    echo -e "${BOLD}RESULT: ${GREEN}PASS${NC} (${PASS_COUNT} passed, ${WARN_COUNT} warnings)"
    exit 0
else
    echo -e "${BOLD}RESULT: ${RED}FAIL${NC} (${PASS_COUNT} passed, ${FAIL_COUNT} failed, ${WARN_COUNT} warnings)"
    exit 1
fi
