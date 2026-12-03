#!/usr/bin/env bash
# The leak scan of web-e2e.sh, on its own so it can be tested (web/scripts/leak-scan.test.ts).
#
# Usage:  scripts/verify/web-leak-scan.sh <secrets file> <log>...
#   Every non-empty line of the secrets file (0600, written by the journeys) is looked for in each log, and so is any
#   token-shaped string of the network: oni_ (invites, key claims), ons_ (dashboard sessions), onk_ (API keys), onp_
#   (patient links), onps_ (patient sessions), onf_ (file links), whsec_ (webhook signing secrets).
#   The secrets are read by grep from the FILE (-f): never put on a command line, where `ps` would show them to other
#   local users (web review r1, SEC-7). Nothing found is printed — only counts and the log's name.
# Prints "<n> leaks" on its last line; exits 0 when there is none, 1 otherwise, 2 on bad usage.
set -uo pipefail

SECRETS="${1:-}"
[[ -n "$SECRETS" && -f "$SECRETS" && $# -ge 2 ]] || { echo "usage: web-leak-scan.sh <secrets file> <log>..." >&2; exit 2; }
shift
TOKEN_SHAPE='(oni|ons|onk|onps|onp|onf|whsec)_[A-Za-z0-9_-]{8,}'

# grep -f with an empty pattern file matches nothing on BSD grep but EVERY line on GNU grep: drop empty lines first.
PATTERNS="$(mktemp)"; trap 'rm -f "$PATTERNS"' EXIT
grep -v '^$' "$SECRETS" > "$PATTERNS" || true

LEAKS=0
for log in "$@"; do
  [[ -f "$log" ]] || { echo "  missing log: $(basename "$log")" >&2; LEAKS=$((LEAKS + 1)); continue; }
  if [[ -s "$PATTERNS" ]]; then
    hits=$(grep -cFf "$PATTERNS" "$log")
    if [[ "$hits" != "0" ]]; then
      echo "  leak: $hits line(s) of $(basename "$log") hold a run secret" >&2; LEAKS=$((LEAKS + hits))
    fi
  fi
  shaped=$(grep -cE "$TOKEN_SHAPE" "$log")
  if [[ "$shaped" != "0" ]]; then
    echo "  leak: $shaped line(s) of $(basename "$log") hold a token-shaped string" >&2; LEAKS=$((LEAKS + shaped))
  fi
done
echo "$LEAKS leaks"
[[ "$LEAKS" == "0" ]]
