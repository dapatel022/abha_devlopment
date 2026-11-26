"""The identifier guard: refuses health identifiers, phone numbers, email addresses
and person-describing keys wherever they must never be written (audit rows, outbox
payloads, free-text fields, attribution headers).

Started from online-clinic/abha-identity-service/app/services/audit.py; reworked
after two review rounds of this project. The rules, and why:

* EXEMPT BY PROVENANCE, NEVER BY KEY NAME. Values this service generates carry a
  prefix (``sr_`` subject references, ``kf_`` key fingerprints) or are UUIDs or
  64+-character hex digests with a letter; only those are exempt — and only in payloads
  the SERVER builds. Caller-supplied text (headers, names) gets no exemption at all
  (``caller_supplied=True``), because a caller can type a value of that shape. (A key-name exemption let a
  member-chosen ``local_patient_id`` — often the patient's mobile number — into
  the append-only audit table. A bare-hex exemption refused about 1 in 3,000,000
  all-digit subject references forever, and let crafted values through.)
* MATCH THE SHAPES PEOPLE WRITE: ABHA 2-4-4-4, Aadhaar 4-4-4, Indian mobiles
  (10 digits, 5-5, 3-3-4, 4-3-3, 2-2-2-2-2, with +91/91/0 and brackets), ABHA
  addresses (@abdm, @sbx, legacy @ndhm), email addresses. Separators: space . - /
  _ , en dash, em dash, minus sign; zero-width characters are removed first;
  non-ASCII digits (Devanagari, full-width...) are read as digits.
* BARE DIGIT RUNS: 14 digits (ABHA length) or 15+ are always refused. 12 digits are
  refused only when the Verhoeff check digit is valid — every real Aadhaar number has
  one, while lab accession numbers (date + sequence) mostly do not, so ordinary
  reference numbers are not refused 10 times out of 10. 13 digits (EAN barcodes,
  epoch milliseconds) are not identifier lengths.
* KEY NAMES are normalised (lower case, no _ - or spaces) and matched by substring
  for phone/mobile/Aadhaar/ABHA/email/OTP/birth/patient-id words, by suffix for
  person names (``*name`` except a short allowlist like ``legalname``), and exactly
  for short words that would over-match.
"""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal
from typing import Any

from app.security.verhoeff import is_valid as verhoeff_valid


class AuditPolicyError(ValueError):
    """A caller or code path tried to put an identifier where it must not go."""


_S = r"(?:[\s.\-/_,|:\u2013\u2014\u2212]{1,3})"  # separators people type, up to 3 in a row
_DIGIT_RUN = re.compile(r"[0-9]{12,}")
_ABHA_NUMBER = re.compile(rf"(?<![0-9])[0-9]{{2}}{_S}[0-9]{{4}}{_S}[0-9]{{4}}{_S}[0-9]{{4}}(?![0-9])")
_AADHAAR = re.compile(rf"(?<![0-9])[0-9]{{4}}{_S}[0-9]{{4}}{_S}[0-9]{{4}}(?![0-9])")
_MOBILE = re.compile(
    rf"(?<![0-9])(?:\+?91{_S}?|0)?"
    rf"(?:[6-9][0-9]{{9}}"
    rf"|[6-9][0-9]{{4}}{_S}[0-9]{{5}}"
    rf"|[6-9][0-9]{{2}}{_S}[0-9]{{3}}{_S}[0-9]{{4}}"
    rf"|[6-9][0-9]{{3}}{_S}[0-9]{{3}}{_S}[0-9]{{3}}"
    rf"|[6-9][0-9]{_S}[0-9]{{2}}{_S}[0-9]{{2}}{_S}[0-9]{{2}}{_S}[0-9]{{2}})"
    rf"(?![0-9])"
)
_ABHA_ADDRESS = re.compile(r"[A-Za-z0-9._-]+@(?:abdm|sbx|ndhm)\b", re.IGNORECASE)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
_BRACKETS = dict.fromkeys(map(ord, "()"), None)

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)
_GENERATED = re.compile(r"^(?:sr_[0-9a-f]{32}|kf_[0-9a-f]{12}|(?=[0-9a-f]*[a-f])[0-9a-f]{64,})$")
#: Server-made actor handles: "<prefix>:<uuid>" (plan 04B round 2, data N-1). A UUID's digit groups look like an
#: Aadhaar or a mobile number about 1.2 % of the time once a prefix stops the bare-UUID exemption, so these are exempt
#: by provenance too — only where the SERVER builds the value (``allow_generated``); a caller who types one is scanned.
GENERATED_HANDLE_PREFIXES = ("patient_link", "key", "membership")
_HANDLE = re.compile(rf"^(?:{'|'.join(GENERATED_HANDLE_PREFIXES)}):"
                     r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)

_KEY_PARTS = ("phone", "mobile", "aadha", "abha", "email", "password", "passwd", "secret", "birth",
              "whatsapp", "msisdn", "patientid")
#: Matched as whole words of the key (``otp_hash``, ``otpCode``, ``home_address``), so that
#: ``slot_preference`` is not caught by "otp".
_KEY_TOKENS = {"otp", "dob", "mrn", "uhid", "pan", "uid", "contact", "address", "guardian", "relation",
               "location", "lat", "lng", "lon", "latitude", "longitude"}
_KEY_EXACT = {"token", "key", "apikey", "rawkey", "healthid", "policynumber", "membernumber"}
_NAME_KEYS_ALLOWED = {"legalname", "keyname", "eventname", "servicename", "testname", "tablename",
                      "labname", "facilityname", "panelname", "drugname", "filename"}
_TOKEN_SPLIT = re.compile(r"[\s_\-]+|(?<=[a-z0-9])(?=[A-Z])")


def _normalise_text(value: str) -> str:
    """NFKC (full-width ＠ → @, superscript/circled digits → digits), drop every invisible
    format character (soft hyphen, zero-width, bidi marks: Unicode category Cf), drop
    brackets, then read any remaining non-ASCII decimal digit as its ASCII digit."""
    value = unicodedata.normalize("NFKC", value)
    value = "".join(ch for ch in value if unicodedata.category(ch) != "Cf").translate(_BRACKETS)
    if value.isascii():
        return value
    return "".join(str(unicodedata.decimal(ch)) if ch.isdecimal() and not ch.isascii() else ch for ch in value)


def _digit_runs_are_identifiers(text: str) -> bool:
    return any(len(run) >= 14 or (len(run) == 12 and verhoeff_valid(run)) for run in _DIGIT_RUN.findall(text))


def looks_like_identifier(value: Any, *, allow_generated: bool = True) -> bool:
    """``allow_generated=False`` for CALLER-SUPPLIED text: the generated-value exemption is about
    provenance, and a caller can type something shaped like a generated value."""
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, (float, Decimal)):
        if value != value or value in (float("inf"), float("-inf")):
            return False
        value = str(int(value))  # the integer part is where an identifier would be
    elif isinstance(value, int):
        value = str(value)
    if not isinstance(value, str):
        return False
    if allow_generated and (_UUID.match(value) or _GENERATED.match(value) or _HANDLE.match(value)):
        return False
    text = _normalise_text(value)
    return bool(
        _digit_runs_are_identifiers(text)
        or _ABHA_NUMBER.search(text)
        or _AADHAAR.search(text)
        or _MOBILE.search(text)
        or _ABHA_ADDRESS.search(text)
        or _EMAIL.search(text)
    )


def is_forbidden_key(key: str) -> bool:
    key = unicodedata.normalize("NFKC", key)
    tokens = {t.lower() for t in _TOKEN_SPLIT.split(key) if t}
    k = re.sub(r"[\s_\-]", "", key.lower())
    if k in _KEY_EXACT or tokens & _KEY_TOKENS or any(part in k for part in _KEY_PARTS):
        return True
    return k.endswith("name") and k not in _NAME_KEYS_ALLOWED


def assert_no_identifier(value: Any, field: str, *, caller_supplied: bool = False) -> None:
    """Refuse one value. At the EDGE (headers, free text typed by a caller) pass
    ``caller_supplied=True``: no generated-value exemption applies there."""
    if looks_like_identifier(value, allow_generated=not caller_supplied):
        raise AuditPolicyError(
            f"'{field}' looks like it contains a health identifier, phone number or email address. "
            "Those are stored protected and referenced by id, never written into free text."
        )


def assert_clean_payload(payload: Any, path: str = "detail") -> None:
    """Recursively refuse identifiers anywhere in a payload: keys, nested dicts, lists, scalars."""
    if isinstance(payload, dict):
        for key, value in payload.items():
            if is_forbidden_key(str(key)):
                raise AuditPolicyError(f"'{path}.{key}' is not allowed: these rows carry ids, never identifiers")
            assert_no_identifier(str(key), f"{path}.<key>")
            assert_clean_payload(value, f"{path}.{key}")
        return
    if isinstance(payload, (list, tuple)):
        for index, value in enumerate(payload):
            assert_clean_payload(value, f"{path}[{index}]")
        return
    assert_no_identifier(payload, path)
