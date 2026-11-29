"""Every OUTGOING ABDM body, written down ONCE (review round 1, spec M-7; plan Global Constraints "body shapes written
down once"). Part B corrects a field HERE, not in six modules.

SOURCE: the research note docs/research/06-abdm-hiecm-v3.md (§2.2–2.6), which read the docs pages on 2026-11-28 —
NOT re-read here (ledger Ruling G0-1). Each field is marked:
  [R] named in the research (CONFIRMED against the research, not yet against the sandbox);
  [U] UNCONFIRMED — our own reading or general knowledge; Part B (B1–B7) checks it on the sandbox.
ABDM's bodies TO US are the fake gateway's fixtures (``tests/fake_abdm/fixtures``, each with its ``_source``).
"""

from __future__ import annotations

from datetime import datetime


def reply(request_id) -> dict:
    """``response.requestId`` [R] — every reply names the callback it answers."""
    return {"response": {"requestId": str(request_id)}}


# ------------------------------------------------------------------------------------------- HIP-initiated linking
def generate_link_token(*, abha_address: str, name: str, gender: str, year_of_birth: int | None,
                        abha_number: str | None) -> dict:
    """token/generate-token: abhaAddress [R], name [R], gender [R] (M/F/O [U]), yearOfBirth [R], abhaNumber [R]
    (hyphenated 14 digits [U]); absent values are left out [U]."""
    body = {"abhaAddress": abha_address, "name": name, "gender": gender, "yearOfBirth": year_of_birth}
    if abha_number:
        body["abhaNumber"] = abha_number
    return {k: v for k, v in body.items() if v is not None}


def care_context_list(*, patient_reference: str, patient_display: str, care_contexts: list[tuple[str, str]]) -> list:
    """patient[] [R]: referenceNumber [R], display [R], careContexts[{referenceNumber, display}] [R], hiType [R]
    ("DiagnosticReport" [R]), count [U]."""
    return [{"referenceNumber": patient_reference, "display": patient_display,
             "careContexts": [{"referenceNumber": ref, "display": display} for ref, display in care_contexts],
             "hiType": "DiagnosticReport", "count": len(care_contexts)}]


def link_care_context(*, abha_address: str, patient_reference: str, patient_display: str, reference: str,
                      display: str) -> dict:
    """link/carecontext: abhaAddress [R] + patient[] (care_context_list) [R]; X-LINK-TOKEN header [R]."""
    return {"abhaAddress": abha_address, "patient": care_context_list(
        patient_reference=patient_reference, patient_display=patient_display, care_contexts=[(reference, display)])}


def context_notify(*, abha_address: str, reference: str, created: datetime, hip_id: str) -> dict:
    """link/context/notify: notification.patient.id [R], careContextReference [R], hiTypes [R], date [R] (ISO 8601
    with offset [U]), hip.id [R]."""
    return {"notification": {"patient": {"id": abha_address}, "careContextReference": reference,
                             "hiTypes": ["DiagnosticReport"], "date": created.isoformat(), "hip": {"id": hip_id}}}


def sms_notify(*, phone: str, hip_id: str, hip_name: str) -> dict:
    """patients/sms/notify2: notification.phoneNo [R] (the LAST 10 DIGITS, no +91 [U]), hip.id [R], hip.name [R]."""
    return {"notification": {"phoneNo": phone[-10:], "hip": {"id": hip_id, "name": hip_name}}}


# ------------------------------------------------------------------------------------------- user-initiated linking
def on_discover(request_id, *, transaction_id: str, patient: list | None, error: dict | None) -> dict:
    """on-discover: transactionId [R], patient[] (care_context_list) [R] or error{code, message} [R]; matchedBy [U]
    (our addition: always ["ABHA_ADDRESS"]); the no-match code ABDM-1010 [U] (A11-1)."""
    body: dict = {"transactionId": transaction_id, **reply(request_id)}
    if patient:
        body["patient"] = patient
        body["matchedBy"] = ["ABHA_ADDRESS"]
    else:
        body["error"] = dict(error or {})
    return body


def on_link_init(request_id, *, transaction_id: str, link_reference: str | None = None,
                 expiry: str | None = None, error: dict | None = None) -> dict:
    """link/care-context/on-init: transactionId [R], link{referenceNumber [R], authenticationType "DIRECT" [R],
    meta{communicationMedium "MOBILE" [R], communicationHint "OTP" [U], communicationExpiry [R]}} or error [R]."""
    body: dict = {"transactionId": transaction_id, **reply(request_id)}
    if error is not None:
        body["error"] = dict(error)
    else:
        body["link"] = {"referenceNumber": link_reference, "authenticationType": "DIRECT",
                        "meta": {"communicationMedium": "MOBILE", "communicationHint": "OTP",
                                 "communicationExpiry": expiry}}
    return body


def on_link_confirm(request_id, *, patient: list | None, error: dict | None) -> dict:
    """link/care-context/on-confirm: patient[] (care_context_list) [R] or error [R] (ABDM-1011 [U])."""
    body: dict = reply(request_id)
    if patient:
        body["patient"] = patient
    else:
        body["error"] = dict(error or {})
    return body


# ------------------------------------------------------------------------------------------- consent and data flow
def consent_on_notify(request_id, *, consent_id: str) -> dict:
    """consent/request/hip/on-notify: acknowledgement{status "OK" [R], consentId [R]}."""
    return {"acknowledgement": {"status": "OK", "consentId": consent_id}, **reply(request_id)}


def hi_on_request(request_id, *, transaction_id: str, error: tuple[str, str] | None) -> dict:
    """health-information/hip/on-request: hiRequest{transactionId [R], sessionStatus ACKNOWLEDGED|ERRORED [R]},
    error{code, message} [R]; our refusal codes except ABDM-1063 [U] (A10-4)."""
    body: dict = {"hiRequest": {"transactionId": transaction_id,
                                "sessionStatus": "ERRORED" if error else "ACKNOWLEDGED"}, **reply(request_id)}
    if error:
        body["error"] = {"code": error[0], "message": error[1]}
    return body


def key_material(*, public_key_b64: str, nonce_b64: str, expiry: str) -> dict:
    """keyMaterial [R: "ECDH, Curve25519, our public key, expiry, nonce"]: the field names cryptoAlg, curve,
    dhPublicKey{expiry, parameters, keyValue}, nonce [U — general knowledge] (spec R-14)."""
    return {"cryptoAlg": "ECDH", "curve": "Curve25519",
            "dhPublicKey": {"expiry": expiry, "parameters": "Curve25519/32byte random key", "keyValue": public_key_b64},
            "nonce": nonce_b64}


def push_page(*, number: int, total: int, transaction_id: str, entries: list[dict], keys: dict) -> dict:
    """The dataPushUrl page: pageNumber [R], pageCount [R], transactionId [R], entries[{content, media
    "application/fhir+json", checksum (MD5 hex [U], A5-3), careContextReference}] [R], keyMaterial [R] — one entry and
    a fresh key per page (review round 1, P-11 [U]: B5 confirms HIUs accept per-page key material)."""
    return {"pageNumber": number, "pageCount": total, "transactionId": transaction_id, "entries": entries,
            "keyMaterial": keys}


def push_entry(*, content: str, checksum: str, reference: str) -> dict:
    return {"content": content, "media": "application/fhir+json", "checksum": checksum,
            "careContextReference": reference}


def hi_notify(*, consent_id: str, transaction_id: str, done_at: str, hip_id: str, ok: bool,
              statuses: list[tuple[str, str, str]]) -> dict:
    """health-information/notify [R: "sessionStatus", "hiStatus"]: notification{consentId, transactionId, doneAt,
    notifier{type HIP, id}, statusNotification{sessionStatus TRANSFERRED|FAILED, hipId, statusResponses[
    {careContextReference, hiStatus DELIVERED|ERRORED, description}]}} — the field names other than sessionStatus and
    hiStatus [U] (spec R-14); our description codes [U] (R1-5)."""
    return {"notification": {
        "consentId": consent_id, "transactionId": transaction_id, "doneAt": done_at,
        "notifier": {"type": "HIP", "id": hip_id},
        "statusNotification": {"sessionStatus": "TRANSFERRED" if ok else "FAILED", "hipId": hip_id,
                               "statusResponses": [{"careContextReference": r, "hiStatus": s, "description": d}
                                                   for r, s, d in statuses]}}}


# ------------------------------------------------------------------------------------------- M1 (ABHA verification)
def abha_login_otp(*, encrypted_number: str) -> dict:
    """profile/login/request/otp: scope ["abha-login", "mobile-verify"] [R], loginHint "abha-number" [R], loginId
    (RSA-OAEP-SHA1 of the number [R]), otpSystem "abdm" [R]."""
    return {"scope": ["abha-login", "mobile-verify"], "loginHint": "abha-number", "loginId": encrypted_number,
            "otpSystem": "abdm"}


def abha_login_verify(*, txn: str, encrypted_otp: str) -> dict:
    """profile/login/verify: scope [R], authData{authMethods ["otp"], otp{txnId, otpValue}} [R]."""
    return {"scope": ["abha-login", "mobile-verify"],
            "authData": {"authMethods": ["otp"], "otp": {"txnId": txn, "otpValue": encrypted_otp}}}


def abha_verify_user(*, abha_number: str, txn: str) -> dict:
    """profile/login/verify/user: ABHANumber [R], txnId [R]; the T-token header name [U] (A7-2)."""
    return {"ABHANumber": abha_number, "txnId": txn}


def phr_search(*, abha_address: str) -> dict:
    """phr/web/login/abha/search: abhaAddress [R]."""
    return {"abhaAddress": abha_address}


def phr_login_otp(*, encrypted_address: str) -> dict:
    """phr/web/login/abha/request/otp: scope ["abha-address-login", "mobile-verify"] [U — the research names only
    "abha-login", spec R-5], loginHint "abha-address" [R], loginId [R], otpSystem "abdm" [R]."""
    return {"scope": ["abha-address-login", "mobile-verify"], "loginHint": "abha-address",
            "loginId": encrypted_address, "otpSystem": "abdm"}


def phr_login_verify(*, txn: str, encrypted_otp: str) -> dict:
    """phr/web/login/abha/verify: scope [U, as phr_login_otp], authData [R]; the profile is read from its answer [U]
    (A7-3)."""
    return {"scope": ["abha-address-login", "mobile-verify"],
            "authData": {"authMethods": ["otp"], "otp": {"txnId": txn, "otpValue": encrypted_otp}}}
