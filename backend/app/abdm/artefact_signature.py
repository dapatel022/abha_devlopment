"""Review round 2 (Q-14 — B8 as a hard gate): the consent artefact's signature, VERIFIED before anything is served.

A seam like ``tokens.verifier()``: ``verify(notification)`` is True only when ``notification.signature`` is a valid
RSASSA-PKCS1-v1_5 / SHA-256 signature over the CANONICAL JSON of ``notification.consentDetail`` (keys sorted, no
spaces, UTF-8) by one of ABDM_CONSENT_SIGNATURE_PUBLIC_KEYS. That format is OUR reading of ABDM's consent artefact
(research §2.5) — UNCONFIRMED until Part B (B5/B8) checks it against the sandbox; the fake gateway signs with its own
TEST key the same way, so the path runs in every test. With ABDM_CONSENT_SIGNATURE_VERIFY=NONE (local/test only)
nothing verifies — and an artefact that did not verify is stored but NEVER served (``transfer._refuse_reason``).
The signature and the detail are never logged.
"""

from __future__ import annotations

import base64
import binascii
import json

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding

from app.config import get_settings


def canonical_detail(detail: dict) -> bytes:
    return json.dumps(detail, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def names_its_consent(notification: dict, detail: dict) -> bool:
    """Review round 2 (Q-18): the SIGNED detail names the very consent the envelope announces (and, when the detail
    carries a status, the same status) — an envelope cannot re-label a genuine signed detail."""
    signed_id = detail.get("consentId")
    if not isinstance(signed_id, str) or not signed_id or signed_id != notification.get("consentId"):
        return False
    return "status" not in detail or detail.get("status") == notification.get("status")


def verify(notification: dict) -> bool:
    """True when the artefact's signature verifies against a configured key AND its signed detail names the
    notification's consent (Q-18); False for anything else."""
    s = get_settings()
    if s.ABDM_CONSENT_SIGNATURE_VERIFY != "RS256":
        return False
    detail, signature = notification.get("consentDetail"), notification.get("signature")
    if not isinstance(detail, dict) or not isinstance(signature, str) or not signature:
        return False
    if not names_its_consent(notification, detail):
        return False
    try:
        raw = base64.b64decode(signature, validate=True)
    except (binascii.Error, ValueError):
        return False
    from app.security.rsa_keys import load_public_key
    signed = canonical_detail(detail)
    for key in s.ABDM_CONSENT_SIGNATURE_PUBLIC_KEYS:
        try:
            load_public_key(key).verify(raw, signed, padding.PKCS1v15(), hashes.SHA256())
            return True
        except (InvalidSignature, ValueError, TypeError):
            continue
    return False
