"""The DiagnosticReportRecord document bundle (NRCeS ABDM IG v6.5.0; research §2.10; P6-23).

★ SOURCES: profile URLs, the Composition type (SNOMED 721981007 "Diagnostic studies report") and the facility identifier
  systems (sandbox ``hspsbx.abdm.gov.in`` / production ``nhpr.abdm.gov.in``) are from the research note, which read the
  NRCeS pages — NOT from the ``ndhm.in#6.5.0`` package files (not available: ledger Rulings G0-2/G0-3). The
  DocumentReference type (SNOMED 4241000179101 "Laboratory report") and the professional identifier systems are
  UNCONFIRMED; the HL7 validator run is NOT done (A6-3). One constant each to correct.
★ STRUCTURED only when the lab gave the signing pathologist AND a conclusion, the report covers ONE test with a LOINC
  code, and EVERY value has a LOINC code — otherwise PDF-only. No code is ever invented.
★ DETERMINISTIC: every id is a UUIDv5 of the report id and the resource's role, so a retry rebuilds the same bytes; a
  correction (another report id) has new ids and ``meta.versionId`` = its position in the correction chain.
"""

from __future__ import annotations

import base64
import json
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Literal

FhirEnvironment = Literal["sandbox", "production"]

SNOMED = "http://snomed.info/sct"
LOINC = "http://loinc.org"
INTERPRETATION = "http://terminology.hl7.org/CodeSystem/v3-ObservationInterpretation"
PROFILE = "https://nrces.in/ndhm/fhir/r4/StructureDefinition/"
#: The HFR facility id's identifier system per environment (research §2.10 — differs between sandbox and production).
FACILITY_SYSTEM: dict[FhirEnvironment, str] = {"sandbox": "https://hspsbx.abdm.gov.in",
                                               "production": "https://nhpr.abdm.gov.in"}
#: UNCONFIRMED systems (A6-1): our opaque patient reference, a council registration, an HPR id.
PATIENT_REF_SYSTEM = "urn:rhx:abdm:patient-reference"
REGISTRATION_SYSTEM = "urn:rhx:medical-council-registration"
HPR_SYSTEM = "https://hpr.abdm.gov.in"
COMPOSITION_TYPE = {"system": SNOMED, "code": "721981007", "display": "Diagnostic studies report"}
DOCUMENT_TYPE = {"system": SNOMED, "code": "4241000179101", "display": "Laboratory report"}
#: A fixed namespace DERIVED from a name (no literal UUID in app code: test_no_code_names_a_particular_member).
_NS = uuid.uuid5(uuid.NAMESPACE_URL, "urn:rhx:fhir:diagnostic-report-bundle")
_INTERPRETATIONS = {"H", "L", "HH", "LL", "N", "A", "AA"}


@dataclass(frozen=True)
class BundlePatient:
    reference: str
    name: str
    gender: Literal["male", "female", "other", "unknown"]
    birth_date: date | None


@dataclass(frozen=True)
class BundleLab:
    hfr_id: str
    name: str


@dataclass(frozen=True)
class BundlePerson:
    name: str
    registration: str | None
    hpr_id: str | None


@dataclass(frozen=True)
class BundleObservation:
    loinc: str | None
    display: str
    value_quantity: Decimal | None
    comparator: str | None
    value_text: str | None
    unit: str | None
    reference_low: Decimal | None
    reference_high: Decimal | None
    reference_text: str | None
    interpretation: str | None


@dataclass(frozen=True)
class BundleDocument:
    title: str
    pdf: bytes = field(repr=False)


@dataclass(frozen=True)
class ReportBundleInput:
    report_id: uuid.UUID
    version: int
    issued_at: datetime
    order_id: uuid.UUID
    order_created_at: datetime
    test_loinc: str | None
    test_display: str
    patient: BundlePatient
    lab: BundleLab
    requester: BundlePerson | None
    interpreter: BundlePerson | None
    conclusion: str | None
    observations: list[BundleObservation]
    document: BundleDocument | None
    environment: FhirEnvironment
    entered_in_error: bool = False


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _num(value: Decimal) -> int | float:
    return int(value) if value == value.to_integral_value() else float(value)


def structured(inp: ReportBundleInput) -> bool:
    return (not inp.entered_in_error and inp.interpreter is not None and bool(inp.conclusion) and bool(inp.test_loinc)
            and bool(inp.observations) and all(o.loinc for o in inp.observations))


def build_bundle(inp: ReportBundleInput) -> dict:
    def rid(role: str) -> str:
        return str(uuid.uuid5(_NS, f"{inp.report_id}:{role}"))

    issued = _iso(inp.issued_at)
    entries: list[dict] = []

    def add(resource: dict, profile: str) -> dict:
        resource["meta"] = {"versionId": str(inp.version), "lastUpdated": issued, "profile": [PROFILE + profile]}
        entries.append({"fullUrl": f"{resource['resourceType']}/{resource['id']}", "resource": resource})
        return {"reference": f"{resource['resourceType']}/{resource['id']}"}

    composition = {"resourceType": "Composition", "id": rid("composition"),
                   "status": "entered-in-error" if inp.entered_in_error else "final",
                   "type": {"coding": [COMPOSITION_TYPE], "text": "Diagnostic Report"},
                   "date": issued, "title": "Diagnostic Report"}
    comp_ref = add(composition, "DiagnosticReportRecord")
    del comp_ref
    patient = {"resourceType": "Patient", "id": rid("patient"),
               "identifier": [{"system": PATIENT_REF_SYSTEM, "value": inp.patient.reference}],
               "name": [{"text": inp.patient.name}], "gender": inp.patient.gender}
    if inp.patient.birth_date is not None:
        patient["birthDate"] = inp.patient.birth_date.isoformat()
    patient_ref = add(patient, "Patient")
    lab_ref = add({"resourceType": "Organization", "id": rid("lab"),
                   "identifier": [{"system": FACILITY_SYSTEM[inp.environment], "value": inp.lab.hfr_id}],
                   "name": inp.lab.name}, "Organization")

    def practitioner(role: str, person: BundlePerson) -> dict:
        identifiers = []
        if person.hpr_id:
            identifiers.append({"system": HPR_SYSTEM, "value": person.hpr_id})
        if person.registration:
            identifiers.append({"system": REGISTRATION_SYSTEM, "value": person.registration})
        resource = {"resourceType": "Practitioner", "id": rid(role), "name": [{"text": person.name}]}
        if identifiers:
            resource["identifier"] = identifiers
        return add(resource, "Practitioner")

    requester_ref = practitioner("requester", inp.requester) if inp.requester is not None else patient_ref
    service_request = {"resourceType": "ServiceRequest", "id": rid("order"), "status": "completed",
                       "intent": "order", "subject": patient_ref, "requester": requester_ref,
                       "authoredOn": _iso(inp.order_created_at),
                       "code": ({"coding": [{"system": LOINC, "code": inp.test_loinc, "display": inp.test_display}],
                                 "text": inp.test_display} if inp.test_loinc else {"text": inp.test_display})}
    order_ref = add(service_request, "ServiceRequest")
    section: list[dict] = []
    if structured(inp) or inp.entered_in_error:
        report = {"resourceType": "DiagnosticReport", "id": rid("report"),
                  "status": "entered-in-error" if inp.entered_in_error else "final",
                  "code": ({"coding": [{"system": LOINC, "code": inp.test_loinc, "display": inp.test_display}],
                            "text": inp.test_display} if inp.test_loinc else {"text": inp.test_display}),
                  "subject": patient_ref, "issued": issued, "performer": [lab_ref], "basedOn": [order_ref]}
        if not inp.entered_in_error:
            report["resultsInterpreter"] = [practitioner("interpreter", inp.interpreter)]
            report["result"] = [add(_observation(rid(f"obs-{n}"), o, patient_ref, issued), "Observation")
                                for n, o in enumerate(inp.observations)]
            report["conclusion"] = inp.conclusion
        section.append(add(report, "DiagnosticReportLab"))
    if inp.document is not None and not inp.entered_in_error:
        section.append(add({
            "resourceType": "DocumentReference", "id": rid("document"), "status": "current", "docStatus": "final",
            "type": {"coding": [DOCUMENT_TYPE], "text": "Laboratory report"}, "subject": patient_ref, "date": issued,
            "content": [{"attachment": {"contentType": "application/pdf", "language": "en-IN",
                                        "data": base64.b64encode(inp.document.pdf).decode("ascii"),
                                        "title": inp.document.title, "creation": issued}}]}, "DocumentReference"))
    composition.update(subject=patient_ref, author=[lab_ref], custodian=lab_ref,
                       attester=[{"mode": "legal", "party": lab_ref}],
                       section=[{"title": "Diagnostic Report", "code": {"coding": [COMPOSITION_TYPE]},
                                 "entry": section}])
    return {"resourceType": "Bundle", "id": rid("bundle"),
            "meta": {"versionId": str(inp.version), "lastUpdated": issued,
                     "profile": [PROFILE + "DocumentBundle"]},
            "identifier": {"system": "urn:ietf:rfc:3986", "value": f"urn:uuid:{rid('bundle')}"},
            "type": "document", "timestamp": issued, "entry": entries}


def _observation(oid: str, o: BundleObservation, patient_ref: dict, issued: str) -> dict:
    obs: dict = {"resourceType": "Observation", "id": oid, "status": "final",
                 "code": {"coding": [{"system": LOINC, "code": o.loinc, "display": o.display}], "text": o.display},
                 "subject": patient_ref, "issued": issued}
    if o.value_quantity is not None:
        quantity: dict = {"value": _num(o.value_quantity)}
        if o.comparator:
            quantity["comparator"] = o.comparator
        if o.unit:
            quantity["unit"] = o.unit
        obs["valueQuantity"] = quantity
    else:
        obs["valueString"] = o.value_text
    rng: dict = {}
    for name, value in (("low", o.reference_low), ("high", o.reference_high)):
        if value is not None:
            rng[name] = {"value": _num(value), **({"unit": o.unit} if o.unit else {})}
    if o.reference_text:
        rng["text"] = o.reference_text
    if rng:
        obs["referenceRange"] = [rng]
    if o.interpretation in _INTERPRETATIONS:
        obs["interpretation"] = [{"coding": [{"system": INTERPRETATION, "code": o.interpretation}]}]
    return obs


def bundle_bytes(bundle: dict) -> bytes:
    """Canonical JSON: sorted keys, UTF-8, no spaces."""
    return json.dumps(bundle, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
