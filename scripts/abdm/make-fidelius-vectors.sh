#!/usr/bin/env bash
# Plan 06 (P6-22): generate byte-for-byte test vectors WITH fidelius-cli (5 key pairs × an ASCII text, a Devanagari text
# and a 1 MB PDF, both directions) into backend/tests/data/fidelius_vectors_cli.json.
#
# ★ NOT RUN in Part A (no fidelius-cli: fetching it needs the owner's permission, ledger Ruling G0-2). The committed
#   backend/tests/data/fidelius_vectors.json holds DERIVED vectors (standards-based), clearly marked as such.
set -euo pipefail
JAR="$(cd "$(dirname "$0")/../../backend" && pwd)/.tools/fidelius-cli.jar"
if [[ ! -r "$JAR" ]]; then
  echo "Refusing: $JAR is missing — run scripts/abdm/fetch-tools.sh first (needs the owner's permission)." >&2
  exit 1
fi
echo "fidelius-cli found: write the comparison as a TEST-ONLY helper under backend/tests/ (throwaway keys, synthetic text, passed by stdin or a 0600 temp file — never argv; review C-3)." >&2
exit 1
