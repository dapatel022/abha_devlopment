"""Plan 06 task A6: bundles are checked against the rules the research read from the NRCeS IG 6.5.0 pages (§2.10).

★ The HL7 validator CLI and the ``ndhm.in#6.5.0`` package are NOT available locally and may not be downloaded without
  the owner's permission (ledger Ruling G0-2 / A6-3): ``test_bundles_pass_the_hapi_validator`` runs only when
  ``backend/.tools/`` holds both, and is SKIPPED with that reason otherwise — the external validation is NOT done.
  ``test_bundles_pass_the_structural_rules`` always runs: the documented must-haves, checked in Python.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_fhir_bundle import _input, _interp

TOOLS = Path(__file__).resolve().parents[1] / ".tools"
PROFILE = "https://nrces.in/ndhm/fhir/r4/StructureDefinition/"


def structural_errors(bundle: dict) -> list[str]:
    errors: list[str] = []
    if bundle.get("resourceType") != "Bundle" or bundle.get("type") != "document":
        errors.append("a document Bundle")
    if not bundle.get("meta", {}).get("versionId") or not bundle.get("timestamp") or not bundle.get("identifier"):
        errors.append("Bundle meta.versionId, timestamp and identifier")
    entries = bundle.get("entry") or []
    resources = {}
    for e in entries:
        r = e.get("resource", {})
        if e.get("fullUrl") != f"{r.get('resourceType')}/{r.get('id')}":
            errors.append(f"relative fullUrl for {r.get('resourceType')}")
        if not r.get("meta", {}).get("profile", [""])[0].startswith(PROFILE):
            errors.append(f"NRCeS profile on {r.get('resourceType')}")
        resources[f"{r.get('resourceType')}/{r.get('id')}"] = r
    if not entries or entries[0]["resource"].get("resourceType") != "Composition":
        return [*errors, "the first entry is a Composition"]

    def refs(node):
        if isinstance(node, dict):
            if set(node) == {"reference"}:
                yield node["reference"]
            for v in node.values():
                yield from refs(v)
        elif isinstance(node, list):
            for v in node:
                yield from refs(v)
    for ref in refs(bundle):
        if ref not in resources:
            errors.append(f"unresolved reference {ref}")
    comp = entries[0]["resource"]
    for field in ("status", "type", "subject", "author", "date", "title", "attester", "section"):
        if not comp.get(field):
            errors.append(f"Composition.{field}")
    party = resources.get((comp.get("attester") or [{}])[0].get("party", {}).get("reference", ""))
    if not party or party.get("resourceType") != "Organization" or not party.get("identifier"):
        errors.append("Composition.attester.party is an Organization with its facility identifier")
    section = (comp.get("section") or [{}])[0].get("entry", [])
    if not 1 <= len(section) <= 2:
        errors.append("one section with 1-2 entries")
    for r in resources.values():
        kind = r["resourceType"]
        if kind == "DiagnosticReport" and r.get("status") != "entered-in-error":
            for field in ("status", "code", "result", "conclusion", "resultsInterpreter", "subject"):
                if not r.get(field):
                    errors.append(f"DiagnosticReportLab.{field}")
            if r.get("code", {}).get("coding", [{}])[0].get("system") != "http://loinc.org":
                errors.append("DiagnosticReportLab.code is LOINC")
        if kind == "Observation" and (not r.get("status") or not r.get("code") or not r.get("subject")):
            errors.append("Observation status/code/subject")
        if kind == "ServiceRequest":
            for field in ("status", "intent", "subject", "requester"):
                if not r.get(field):
                    errors.append(f"ServiceRequest.{field}")
        if kind == "DocumentReference" and (not r.get("status") or not r.get("content")):
            errors.append("DocumentReference status/content")
    return errors


@pytest.mark.parametrize("variant", ["pdf_only", "structured", "family", "entered_in_error", "production"])
def test_bundles_pass_the_structural_rules(variant):
    from app.fhir.diagnostic_report import build_bundle
    inp = {"pdf_only": _input(), "structured": _input(interpreter=_interp(), conclusion="Raised."),
           "family": _input(requester=None, interpreter=_interp(), conclusion="Raised."),
           "entered_in_error": _input(entered_in_error=True), "production": _input(environment="production")}[variant]
    assert structural_errors(build_bundle(inp)) == []


def test_the_structural_rules_catch_a_broken_bundle():
    from app.fhir.diagnostic_report import build_bundle
    b = build_bundle(_input(interpreter=_interp(), conclusion="Raised."))
    b["entry"][0]["fullUrl"] = "urn:uuid:" + b["entry"][0]["resource"]["id"]
    for e in b["entry"]:
        if e["resource"]["resourceType"] == "DiagnosticReport":
            del e["resource"]["conclusion"]
    errors = structural_errors(b)
    assert "relative fullUrl for Composition" in errors and "DiagnosticReportLab.conclusion" in errors


def test_bundles_pass_the_hapi_validator(tmp_path):
    jar, ig = TOOLS / "validator_cli.jar", TOOLS / "ndhm.in-6.5.0.tgz"
    if not (jar.exists() and ig.exists() and shutil.which("java")):
        pytest.skip("HL7 validator run NOT done: the validator CLI and ndhm.in#6.5.0 are not in backend/.tools and "
                    "fetching them needs the owner's permission (run scripts/abdm/fetch-tools.sh once allowed)")
    from app.fhir.diagnostic_report import build_bundle
    files = []
    for name, inp in (("pdf_only", _input()), ("structured", _input(interpreter=_interp(), conclusion="Raised."))):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(build_bundle(inp)))
        files.append(str(path))
    done = subprocess.run(["java", "-jar", str(jar), *files, "-version", "4.0.1", "-ig", str(ig), "-tx", "n/a"],
                          capture_output=True, text=True, timeout=600)
    assert done.returncode == 0 and "Error" not in done.stdout, done.stdout[-3000:]
