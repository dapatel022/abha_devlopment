#!/usr/bin/env bash
# Plan 06 (P6-22, Task A5/A6): fetch the TEST-TIME tools into the gitignored backend/.tools/ — the HL7 FHIR validator
# CLI 6.2.1, the NRCeS package ndhm.in#6.5.0 and a tagged fidelius-cli release — each checked against a pinned SHA-256.
#
# ★ NOT RUN in Part A: downloading software needs the OWNER's permission (ledger Ruling G0-2). The pins below are EMPTY on
#   purpose; the script refuses to run until the owner (1) agrees, (2) fills each pin from the publisher's release page.
set -euo pipefail
TOOLS="$(cd "$(dirname "$0")/../../backend" && pwd)/.tools"
VALIDATOR_URL="https://github.com/hapifhir/org.hl7.fhir.core/releases/download/6.2.1/validator_cli.jar"
VALIDATOR_SHA256=""        # owner: fill from the release page
NDHM_URL="https://packages.fhir.org/ndhm.in/6.5.0"
NDHM_SHA256=""             # owner: fill
FIDELIUS_URL=""            # owner: a tagged release jar of github.com/mgrmtech/fidelius-cli
FIDELIUS_SHA256=""         # owner: fill
if [[ -z "$VALIDATOR_SHA256" || -z "$NDHM_SHA256" || -z "$FIDELIUS_URL" || -z "$FIDELIUS_SHA256" ]]; then
  echo "Refusing: the SHA-256 pins are not filled. Downloading these tools needs the owner's permission (plan 06, G0-2)." >&2
  exit 1
fi
mkdir -p "$TOOLS"
fetch() {  # url, file, sha256
  curl -fsSL --proto '=https' -o "$TOOLS/$2.part" "$1"
  echo "$3  $TOOLS/$2.part" | shasum -a 256 -c - >/dev/null || { echo "checksum mismatch: $2" >&2; rm -f "$TOOLS/$2.part"; exit 1; }
  mv "$TOOLS/$2.part" "$TOOLS/$2"
}
fetch "$VALIDATOR_URL" validator_cli.jar "$VALIDATOR_SHA256"
fetch "$NDHM_URL" ndhm.in-6.5.0.tgz "$NDHM_SHA256"
fetch "$FIDELIUS_URL" fidelius-cli.jar "$FIDELIUS_SHA256"
echo "tools in $TOOLS"
