"""Plan 06 task A6: the FHIR DiagnosticReportRecord bundle (NRCeS IG 6.5.0 shape, research §2.10; P6-23) and the lab's
new upload fields — the signing pathologist and a short conclusion (P6-28, OD6-8)."""

from __future__ import annotations

import base64
import json
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import text

from tests.abdm_helpers import HFR_A, lab_with_hfr
from tests.results_helpers import PDF, H, add_report, at_sample, upload, values_for

ISSUED = datetime(2026, 12, 3, 6, 30, tzinfo=timezone.utc)
INTERP = {"name": "Dr Lata Path", "registration_number": "KMC/PATH/101", "hpr_id": "71234567890123"}


def _input(**over):
    from app.fhir.diagnostic_report import (
        BundleDocument,
        BundleLab,
        BundleObservation,
        BundlePatient,
        BundlePerson,
        ReportBundleInput,
    )
    base = dict(
        report_id=uuid.UUID("7b1e1f5e-7f0e-4b7c-9d6a-2f9f3c1a0001"), version=1, issued_at=ISSUED,
        order_id=uuid.UUID("7b1e1f5e-7f0e-4b7c-9d6a-2f9f3c1a0002"), order_created_at=ISSUED,
        test_loinc="4548-4", test_display="Hemoglobin A1c",
        patient=BundlePatient(reference="RHXPATIENTREF", name="Meena Test", gender="female",
                              birth_date=date(1984, 5, 1)),
        lab=BundleLab(hfr_id=HFR_A, name="Near Lab – TEST ONLY"),
        requester=BundlePerson(name="Dr Order Doc", registration="KA/ORD/1", hpr_id=None),
        interpreter=None, conclusion=None,
        observations=[BundleObservation(loinc="4548-4", display="Hemoglobin A1c", value_quantity=Decimal("6.1"),
                                        comparator=None, value_text=None, unit="%", reference_low=None,
                                        reference_high=Decimal("5.7"), reference_text=None, interpretation="H")],
        document=BundleDocument(title="Lab report", pdf=b"%PDF-1.7 test"), environment="sandbox")
    base.update(over)
    return ReportBundleInput(**base)


def _interp():
    from app.fhir.diagnostic_report import BundlePerson
    return BundlePerson(name=INTERP["name"], registration=INTERP["registration_number"], hpr_id=INTERP["hpr_id"])


def _by_type(bundle):
    out: dict[str, list] = {}
    for e in bundle["entry"]:
        out.setdefault(e["resource"]["resourceType"], []).append(e["resource"])
    return out


def _codes(node):
    if isinstance(node, dict):
        if "coding" in node:
            yield from ((c.get("system"), c.get("code")) for c in node["coding"])
        for v in node.values():
            yield from _codes(v)
    elif isinstance(node, list):
        for v in node:
            yield from _codes(v)


def test_pdf_only_bundle_shape():
    from app.fhir.diagnostic_report import FACILITY_SYSTEM, SNOMED, build_bundle
    b = build_bundle(_input())
    assert b["resourceType"] == "Bundle" and b["type"] == "document" and b["meta"]["versionId"] == "1"
    first = b["entry"][0]["resource"]
    assert first["resourceType"] == "Composition"
    assert first["type"]["coding"][0] == {"system": SNOMED, "code": "721981007", "display": "Diagnostic studies report"}
    for e in b["entry"]:
        assert e["fullUrl"] == f'{e["resource"]["resourceType"]}/{e["resource"]["id"]}'
    party = first["attester"][0]["party"]["reference"]
    orgs = {f"Organization/{o['id']}": o for o in _by_type(b)["Organization"]}
    assert orgs[party]["identifier"][0] == {"system": FACILITY_SYSTEM["sandbox"], "value": HFR_A}
    [doc] = _by_type(b)["DocumentReference"]
    att = doc["content"][0]["attachment"]
    assert att["contentType"] == "application/pdf" and base64.b64decode(att["data"]) == b"%PDF-1.7 test"
    assert "DiagnosticReport" not in _by_type(b)
    assert first["section"][0]["entry"] == [{"reference": f"DocumentReference/{doc['id']}"}]


def test_structured_bundle_when_complete():
    from app.fhir.diagnostic_report import LOINC, build_bundle
    b = build_bundle(_input(interpreter=_interp(), conclusion="HbA1c above target."))
    types = _by_type(b)
    [dr] = types["DiagnosticReport"]
    assert dr["code"]["coding"][0] == {"system": LOINC, "code": "4548-4", "display": "Hemoglobin A1c"}
    assert dr["conclusion"] == "HbA1c above target."
    [obs] = types["Observation"]
    assert dr["result"] == [{"reference": f"Observation/{obs['id']}"}]
    assert obs["valueQuantity"] == {"value": 6.1, "unit": "%"}
    assert obs["referenceRange"][0]["high"] == {"value": 5.7, "unit": "%"}
    assert obs["interpretation"][0]["coding"][0]["code"] == "H"
    practitioners = {f"Practitioner/{p['id']}": p for p in types["Practitioner"]}
    assert practitioners[dr["resultsInterpreter"][0]["reference"]]["name"][0]["text"] == INTERP["name"]
    [sr] = types["ServiceRequest"]
    assert dr["basedOn"] == [{"reference": f"ServiceRequest/{sr['id']}"}]
    assert practitioners[sr["requester"]["reference"]]["name"][0]["text"] == "Dr Order Doc"
    comp = b["entry"][0]["resource"]
    assert {r["reference"] for r in comp["section"][0]["entry"]} == {f"DiagnosticReport/{dr['id']}",
                                                                     f"DocumentReference/{types['DocumentReference'][0]['id']}"}


def test_missing_loinc_falls_back_to_pdf_only():
    from app.fhir.diagnostic_report import BundleObservation, build_bundle
    obs = [BundleObservation(loinc=None, display="Widal O", value_quantity=None, comparator=None,
                             value_text="1:80", unit=None, reference_low=None, reference_high=None, reference_text=None,
                             interpretation=None)]
    for inp in (_input(interpreter=_interp(), conclusion="x", observations=obs),
                _input(interpreter=_interp(), conclusion="x", test_loinc=None),
                _input(interpreter=None, conclusion="x"), _input(interpreter=_interp(), conclusion=None)):
        b = build_bundle(inp)
        assert "DiagnosticReport" not in _by_type(b) and "Observation" not in _by_type(b)
        # No code is invented anywhere: every coding is a fixed pair of the builder or a code the INPUT carried.
        given = {("http://loinc.org", inp.test_loinc)} | {("http://loinc.org", o.loinc) for o in inp.observations}
        assert set(_codes(b)) <= {("http://snomed.info/sct", "721981007"),
                                  ("http://snomed.info/sct", "4241000179101")} | given


def test_family_order_requester_is_patient():
    from app.fhir.diagnostic_report import build_bundle
    b = build_bundle(_input(requester=None))
    [sr] = _by_type(b)["ServiceRequest"]
    [patient] = _by_type(b)["Patient"]
    assert sr["requester"] == {"reference": f"Patient/{patient['id']}"}
    assert "Practitioner" not in _by_type(b)


def test_deterministic_and_versioned():
    from app.fhir.diagnostic_report import build_bundle, bundle_bytes
    assert bundle_bytes(build_bundle(_input())) == bundle_bytes(build_bundle(_input()))
    corrected = build_bundle(_input(report_id=uuid.uuid4(), version=2))
    first = build_bundle(_input())
    assert corrected["meta"]["versionId"] == "2"
    assert {e["resource"]["id"] for e in corrected["entry"]}.isdisjoint({e["resource"]["id"] for e in first["entry"]})
    raw = bundle_bytes(first)
    assert json.loads(raw) == first and b" " not in raw.split(b'"data"')[0][:20]


def test_production_uses_production_system():
    from app.fhir.diagnostic_report import FACILITY_SYSTEM, build_bundle
    assert FACILITY_SYSTEM["sandbox"] != FACILITY_SYSTEM["production"]
    b = build_bundle(_input(environment="production"))
    [org] = _by_type(b)["Organization"]
    assert org["identifier"][0]["system"] == FACILITY_SYSTEM["production"]


def test_entered_in_error_bundle_has_no_values():
    from app.fhir.diagnostic_report import build_bundle
    b = build_bundle(_input(interpreter=_interp(), conclusion="x", entered_in_error=True))
    assert b["entry"][0]["resource"]["status"] == "entered-in-error"
    [dr] = _by_type(b)["DiagnosticReport"]
    assert dr["status"] == "entered-in-error" and "result" not in dr and "conclusion" not in dr
    assert "Observation" not in _by_type(b) and "DocumentReference" not in _by_type(b)
    assert "6.1" not in json.dumps(b)


def test_no_test_name_in_care_context_display():
    from app.abdm.policy import care_context_display
    display = care_context_display("LabA NET", datetime(2026, 12, 2, 20, 0, tzinfo=timezone.utc))
    assert display == "Lab report, LabA NET, 03 Dec 2026"        # the India date
    for word in ("HbA1c", "Hemoglobin", "6.1", "CBC", "Lipid"):
        assert word.lower() not in display.lower()


def test_fhir_never_imports_abdm():
    import ast
    from pathlib import Path
    for path in (Path(__file__).resolve().parents[1] / "app" / "fhir").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
                assert not any(n.startswith(("app.abdm", "app.billing")) for n in names), path


# --------------------------------------------------------------------------- the lab's upload
async def test_upload_accepts_and_stores_interpreter_and_conclusion(client, make_member_key, owner_conn):
    from tests.orders_helpers import key_headers
    from tests.test_patient_links import open_order
    phone = "+919812306101"
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    rep = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"], interpreter=INTERP,
                           conclusion="All values within the reference ranges.")
    row = (await owner_conn.execute(text("SELECT interpreter_name, interpreter_registration, interpreter_hpr_id, "
                                         "conclusion FROM order_reports WHERE id = :r"), {"r": rep["id"]})).one()
    assert tuple(row) == (INTERP["name"], INTERP["registration_number"], INTERP["hpr_id"],
                          "All values within the reference ranges.")
    clinic = (await client.get(f"/api/v1/orders/{order_id}/results", headers=key_headers(w.clinic))).json()
    [mine] = [r for r in clinic["reports"] if r["id"] == rep["id"]]
    assert mine["conclusion"] == "All values within the reference ranges."
    assert mine["interpreter"] == {"name": INTERP["name"], "registration_number": INTERP["registration_number"],
                                   "hpr_id": INTERP["hpr_id"]}
    patient = (await client.get("/api/v1/patient/order/results", headers=await open_order(client, phone))).json()
    assert "conclusion" not in json.dumps(patient) and INTERP["name"] not in json.dumps(patient)
    assert "Dr Lata Path" not in json.dumps(patient)


async def test_upload_required_mode_refuses_without_interpreter(client, make_member_key, owner_conn, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "ABDM_STRUCTURED_REPORTS", "REQUIRED")
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone="+919812306111")
    await add_report(client, H(w.near), order_id, ["CBC"])                         # no HFR id: not required
    await lab_with_hfr(owner_conn, w.near.member_id)
    r = await add_report(client, H(w.near), order_id, ["HBA1C"], expect=422)
    assert r["detail"]["code"] == "INTERPRETER_REQUIRED"
    r = await add_report(client, H(w.near), order_id, ["HBA1C"], interpreter=INTERP, expect=422)
    assert r["detail"]["code"] == "INTERPRETER_REQUIRED"                          # the conclusion too
    await add_report(client, H(w.near), order_id, ["HBA1C"], interpreter=INTERP, conclusion="Raised.")


@pytest.mark.parametrize("field,value", [("conclusion", "Call 98765 43210 for details"),
                                         ("conclusion", "x" * 301),
                                         ("interpreter", {**INTERP, "hpr_id": "12345"}),
                                         ("interpreter", {**INTERP, "name": "Dr 98765 43210"}),
                                         ("interpreter", {"name": "Dr A"})])
async def test_conclusion_identifier_guarded(client, make_member_key, owner_conn, field, value):
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone="+919812306121")
    file_id = (await upload(client, H(w.near), order_id, PDF))["file_id"]
    payload = {"file_id": file_id, "tests": ["CBC"], "values": values_for("CBC"), field: value}
    r = await client.post(f"/api/v1/lab/orders/{order_id}/reports", json=payload, headers=H(w.near))
    assert r.status_code == 422, r.text


async def test_correction_carries_its_own_interpreter(client, make_member_key, owner_conn):
    from tests.results_helpers import correct
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone="+919812306131")
    rep = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"], interpreter=INTERP,
                           conclusion="First.")
    file_id = (await upload(client, H(w.near), order_id))["file_id"]
    r = await client.post(f"/api/v1/lab/orders/{order_id}/reports/{rep['id']}/correction", headers=H(w.near), json={
        "file_id": file_id, "reason": "VALUE_ERROR", "tests": ["CBC", "HBA1C", "LIPID"],
        "values": values_for("CBC", "HBA1C", "LIPID"), "interpreter": {"name": "Dr Second", "registration_number": "X/2"},
        "conclusion": "Second."})
    assert r.status_code == 201, r.text
    row = (await owner_conn.execute(text("SELECT interpreter_name, conclusion FROM order_reports WHERE id = :r"),
                                    {"r": r.json()["id"]})).one()
    assert tuple(row) == ("Dr Second", "Second.")
    del correct
