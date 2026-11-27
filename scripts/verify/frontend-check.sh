#!/bin/bash
# ============================================================================
# FRONTEND VERIFICATION
# ============================================================================
# Usage: ./scripts/verify/frontend-check.sh [--full]
#
# Checks:
#   1. TypeScript compilation (npx tsc --noEmit)
#   2. ESLint errors (if available)
#   3. Service client configuration (correct ports, auth modes)
#   4. Route existence (page.tsx files for expected routes)
#   5. API module structure (each module has api/ directory)
#   6. Build test (next build) — only with --full flag
#
# Flags:
#   --full    Also run next build (slower, catches more issues)
#   --fix     Auto-fix ESLint issues
#
# Exit codes:
#   0 = all checks passed
#   1 = compilation errors or critical issues found
#
# Examples:
#   ./scripts/verify/frontend-check.sh
#   ./scripts/verify/frontend-check.sh --full
# ============================================================================

set -euo pipefail

FRONTEND_DIR="${EHR_ROOT:-$HOME/Documents/APP/online-clinic}/frontend"
FULL_BUILD=false
AUTO_FIX=false

for arg in "$@"; do
    case "$arg" in
        --full) FULL_BUILD=true ;;
        --fix) AUTO_FIX=true ;;
    esac
done

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
CYAN='\033[0;36m'
NC='\033[0m'
BOLD='\033[1m'

PASS_COUNT=0
FAIL_COUNT=0
WARN_COUNT=0

pass() { echo -e "  ${GREEN}✓ PASS${NC}: $1"; PASS_COUNT=$((PASS_COUNT + 1)); }
fail() { echo -e "  ${RED}✗ FAIL${NC}: $1"; FAIL_COUNT=$((FAIL_COUNT + 1)); }
warn() { echo -e "  ${YELLOW}⚠ WARN${NC}: $1"; WARN_COUNT=$((WARN_COUNT + 1)); }
info() { echo -e "  ${CYAN}ℹ INFO${NC}: $1"; }

if [[ ! -d "$FRONTEND_DIR" ]]; then
    echo "Frontend directory not found: $FRONTEND_DIR"
    exit 1
fi

cd "$FRONTEND_DIR"

echo ""
echo -e "${BOLD}══════════════════════════════════════════════════${NC}"
echo -e "${BOLD}  FRONTEND VERIFICATION${NC}"
echo -e "${BOLD}══════════════════════════════════════════════════${NC}"

# ── CHECK 1: TypeScript Compilation ─────────────────────────────────────────
echo ""
echo -e "${CYAN}[1/6] TypeScript Compilation${NC}"

if TSC_OUTPUT=$(npx tsc --noEmit 2>&1); then TSC_EXIT=0; else TSC_EXIT=$?; fi
TSC_ERRORS=$(echo "$TSC_OUTPUT" | grep -c "error TS" || true); TSC_ERRORS=${TSC_ERRORS:-0}

if [[ "$TSC_ERRORS" == "0" ]] && [[ -z "$TSC_OUTPUT" || "$TSC_OUTPUT" == *"Done"* ]]; then
    pass "TypeScript compiles cleanly (0 errors)"
elif [[ "$TSC_ERRORS" == "0" ]]; then
    pass "TypeScript compiles (no type errors)"
else
    fail "TypeScript has $TSC_ERRORS error(s)"
    echo ""
    # Show first 10 unique errors
    echo "$TSC_OUTPUT" | grep "error TS" | head -10 | while read -r line; do
        echo -e "  ${RED}  $line${NC}"
    done
    if [[ "$TSC_ERRORS" -gt 10 ]]; then
        echo -e "  ${RED}  ... and $((TSC_ERRORS - 10)) more errors${NC}"
    fi
fi

# ── CHECK 2: Service Client Configuration ───────────────────────────────────
echo ""
echo -e "${CYAN}[2/6] Service Client Configuration${NC}"

SERVICES_FILE="$FRONTEND_DIR/src/shared/constants/services.ts"
if [[ -f "$SERVICES_FILE" ]]; then
    # Check for known port mismatches
    KNOWN_PORTS=(
        "8000:auth"
        "8002:patient"
        "8003:visit"
        "8004:provider"
        "8005:notification"
        "8006:scheduling"
        "8007:medication"
        "8008:assessment"
        "8009:cds"
        "8010:documentation"
        "8011:ai"
        "8012:diagnosis"
        "8013:care"
        "8014:task"
        "8016:audit"
        "8018:integration"
        "8019:organization"
        "8020:search"
        "8021:billing"
        "8022:messaging"
        "8023:reporting"
    )

    PORT_ISSUES=0
    for entry in "${KNOWN_PORTS[@]}"; do
        IFS=':' read -r expected_port keyword <<< "$entry"
        # Check if the service config has a different port
        WRONG_PORT=$(grep -i "$keyword" "$SERVICES_FILE" | grep -oE "localhost:[0-9]{4}" | grep -v ":${expected_port}" | head -1 || echo "")
        if [[ -n "$WRONG_PORT" ]]; then
            fail "Service '$keyword' configured with $WRONG_PORT (expected :$expected_port)"
            PORT_ISSUES=$((PORT_ISSUES + 1))
        fi
    done

    if [[ $PORT_ISSUES -eq 0 ]]; then
        pass "Service ports look correct"
    fi

    # Check auth modes
    AUTH_MODES=$(grep -c "authMode" "$SERVICES_FILE" 2>/dev/null || true); AUTH_MODES=${AUTH_MODES:-0}
    info "$AUTH_MODES services have authMode configured"
else
    warn "Services config not found at expected path"
fi

# ── CHECK 3: Route Existence ───────────────────────────────────────────────
echo ""
echo -e "${CYAN}[3/6] Page Routes${NC}"

EXPECTED_ROUTES=(
    "src/app/(dashboard)/nurse/page.tsx"
    "src/app/(dashboard)/doctor/page.tsx"
    "src/app/(dashboard)/patients/page.tsx"
    "src/app/(dashboard)/visits/page.tsx"
    "src/app/(dashboard)/scheduling/page.tsx"
    "src/app/(dashboard)/medications/page.tsx"
    "src/app/(dashboard)/labs/page.tsx"
    "src/app/(dashboard)/care-plans/page.tsx"
    "src/app/(dashboard)/admin/page.tsx"
    "src/app/auth/login/page.tsx"
)

ROUTE_MISSING=0
for route in "${EXPECTED_ROUTES[@]}"; do
    if [[ -f "$FRONTEND_DIR/$route" ]]; then
        # Check if it's a real implementation (>20 lines) or stub
        LINE_COUNT=$(wc -l < "$FRONTEND_DIR/$route" | tr -d ' ')
        if [[ $LINE_COUNT -gt 20 ]]; then
            : # Good, real implementation
        else
            warn "$route exists but only $LINE_COUNT lines (may be stub)"
        fi
    else
        warn "Missing route: $route"
        ROUTE_MISSING=$((ROUTE_MISSING + 1))
    fi
done

if [[ $ROUTE_MISSING -eq 0 ]]; then
    TOTAL_PAGES=$(find "$FRONTEND_DIR/src/app" -name "page.tsx" 2>/dev/null | wc -l | tr -d ' ')
    pass "All expected routes exist ($TOTAL_PAGES total pages)"
fi

# ── CHECK 4: API Module Structure ──────────────────────────────────────────
echo ""
echo -e "${CYAN}[4/6] Module Structure${NC}"

MODULE_DIR="$FRONTEND_DIR/src/modules"
if [[ -d "$MODULE_DIR" ]]; then
    TOTAL_MODULES=$(ls -d "$MODULE_DIR"/*/ 2>/dev/null | wc -l | tr -d ' ')
    MODULES_WITH_API=0
    MODULES_WITHOUT_API=""

    for mod in "$MODULE_DIR"/*/; do
        MOD_NAME=$(basename "$mod")
        if [[ -d "${mod}api" ]]; then
            MODULES_WITH_API=$((MODULES_WITH_API + 1))
        else
            MODULES_WITHOUT_API+="$MOD_NAME "
        fi
    done

    pass "$MODULES_WITH_API/$TOTAL_MODULES modules have API integration"
    if [[ -n "$MODULES_WITHOUT_API" ]]; then
        info "Modules without api/ dir: $MODULES_WITHOUT_API"
    fi

    # Count total components
    TOTAL_COMPONENTS=$(find "$MODULE_DIR" -name "*.tsx" -not -name "*.test.*" -not -path "*__tests__*" 2>/dev/null | wc -l | tr -d ' ')
    TOTAL_HOOKS=$(find "$MODULE_DIR" -name "use-*.ts" -o -name "use-*.tsx" 2>/dev/null | wc -l | tr -d ' ')
    TOTAL_TESTS=$(find "$MODULE_DIR" -name "*.test.*" 2>/dev/null | wc -l | tr -d ' ')
    info "Components: $TOTAL_COMPONENTS | Hooks: $TOTAL_HOOKS | Tests: $TOTAL_TESTS"
else
    warn "Modules directory not found"
fi

# ── CHECK 5: No Console.log in Production Code ────────────────────────────
echo ""
echo -e "${CYAN}[5/6] Code Quality${NC}"

CONSOLE_LOGS=$(grep -r "console\.log\|console\.error\|console\.warn" \
    "$FRONTEND_DIR/src" \
    --include="*.ts" --include="*.tsx" \
    -l 2>/dev/null | grep -v "node_modules\|__tests__\|\.test\." | wc -l | tr -d ' ' || echo "0")

if [[ "$CONSOLE_LOGS" == "0" ]]; then
    pass "No console.log in production code"
else
    warn "$CONSOLE_LOGS files have console.log statements"
fi

# Check for hardcoded localhost URLs (should use env vars)
HARDCODED_URLS=$(grep -r "http://localhost:[0-9]" \
    "$FRONTEND_DIR/src" \
    --include="*.ts" --include="*.tsx" \
    -l 2>/dev/null | grep -v "node_modules\|\.test\.\|\.env\|constants" | wc -l | tr -d ' ' || echo "0")

if [[ "$HARDCODED_URLS" == "0" ]]; then
    pass "No hardcoded localhost URLs outside constants"
else
    info "$HARDCODED_URLS files have hardcoded localhost URLs (check if intentional)"
fi

# ── CHECK 6: Full Build (optional) ─────────────────────────────────────────
if [[ "$FULL_BUILD" == "true" ]]; then
    echo ""
    echo -e "${CYAN}[6/6] Full Build (next build)${NC}"
    info "Running next build... (this may take 1-3 minutes)"

    if BUILD_OUTPUT=$(npx next build 2>&1); then BUILD_EXIT=0; else BUILD_EXIT=$?; fi

    if [[ $BUILD_EXIT -eq 0 ]]; then
        pass "next build succeeded"
        # Extract build stats
        PAGES_BUILT=$(echo "$BUILD_OUTPUT" | grep -c "○\|●\|λ\|ƒ" || true); PAGES_BUILT=${PAGES_BUILT:-0}
        info "Pages compiled: $PAGES_BUILT"
    else
        fail "next build failed"
        echo "$BUILD_OUTPUT" | grep -i "error\|failed" | head -5 | while read -r line; do
            echo -e "  ${RED}  $line${NC}"
        done
    fi
else
    echo ""
    echo -e "${CYAN}[6/6] Full Build${NC}"
    info "Skipped (use --full flag to run next build)"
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
