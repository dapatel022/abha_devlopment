"""Protection for identifiers at rest (ABHA numbers, ABHA addresses, phone numbers).

Copied from online-clinic/abha-identity-service/app/crypto.py (2026-11-23) and
cleaned for this product. Two operations, for two different jobs:

  ``lookup_digest``  deterministic HMAC-SHA256 — indexable and equality-searchable.
                     The ONLY thing lookups ever compare.
  ``encrypt`` /      Fernet — non-deterministic, used only to show a value back to
  ``decrypt``        someone allowed to see it.

★ WHY BOTH. Finding "the record for this ABHA number" is an equality query, which
  a salted hash cannot answer; a keyed digest can, and is worthless without the
  key. Encryption alone cannot be indexed (fresh IV every call).

★ THE KEY IS THE SECURITY BOUNDARY. A 14-digit ABHA number has one check digit
  and the mask stores the last four, so against a database dump PLUS the HMAC
  key the per-row search space is about 10^10 — minutes. If PII_HMAC_KEY leaks
  for any window, treat every digested value as recovered.

★ PURPOSE SEPARATION. Each digest is taken over ``"<purpose>:<value>"`` so a
  phone number and an ABHA number that happen to share digits never collide, and
  a digest from one column cannot be replayed as a lookup in another.

★★ ROTATION: a dual-key read window. Set PII_*_PREVIOUS to the outgoing keys;
  reads try current then previous, WRITES ALWAYS USE CURRENT (otherwise rotation
  never finishes, because it keeps creating rows it must then convert). Each
  stored row records ``key_fingerprint`` of the key that produced it, so a
  rotation script converts exactly the rows whose fingerprint differs from the
  current key's. (The source service first used an integer version column; after
  one rotation the second rotation matched nothing, reported success, and the
  documented next step retired the only key that could read the data.)
"""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Literal

from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings

DigestPurpose = Literal["abha", "abha_address", "phone", "email", "order_code"]


class DecryptionError(RuntimeError):
    """Ciphertext could not be read with the configured key(s)."""


def _hmac(key: str, message: str) -> str:
    return hmac.new(key.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


def lookup_digest(value: str, *, purpose: DigestPurpose) -> str:
    """Digest for WRITES: current key only. ``value`` must already be normalised."""
    if not value:
        raise ValueError("refusing to digest an empty value")
    return _hmac(get_settings().PII_HMAC_KEY, f"{purpose}:{value}")


def lookup_digests(value: str, *, purpose: DigestPurpose) -> list[str]:
    """Every digest ``value`` could be stored under, current key first. For READS only."""
    digests = [lookup_digest(value, purpose=purpose)]
    previous = get_settings().PII_HMAC_KEY_PREVIOUS
    if previous:
        digests.append(_hmac(previous, f"{purpose}:{value}"))
    return digests


def encrypt(plaintext: str) -> str:
    if plaintext is None:
        raise ValueError("refusing to encrypt None")
    key = get_settings().PII_ENCRYPTION_KEY
    return Fernet(key.encode("utf-8")).encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt(ciphertext: str) -> str:
    """Read a stored value back, or raise DecryptionError.

    Never degrades to "" or a placeholder: a screen showing "no ABHA" for a
    patient who has one is a confidently displayed fact nobody established.
    """
    settings = get_settings()
    raw = ciphertext.encode("utf-8")
    try:
        return Fernet(settings.PII_ENCRYPTION_KEY.encode("utf-8")).decrypt(raw).decode("utf-8")
    except (InvalidToken, ValueError) as exc:
        previous = settings.PII_ENCRYPTION_KEY_PREVIOUS
        if previous:
            try:
                return Fernet(previous.encode("utf-8")).decrypt(raw).decode("utf-8")
            except (InvalidToken, ValueError):
                pass
        raise DecryptionError("value could not be decrypted with the configured key") from exc


def mask_abha(digits: str) -> str:
    """ABHA card layout with the last four visible, e.g. ``XXXX-XXXX-XX-0123``."""
    tail = (digits or "")[-4:]
    return f"XXXX-XXXX-XX-{tail}" if tail else "XXXX-XXXX-XX-XXXX"


def mask_phone(digits: str) -> str:
    """Last four digits of a phone number, e.g. ``******3210``."""
    tail = (digits or "")[-4:]
    return f"******{tail}"


def mask_email(normalised: str) -> str:
    """First character of the local part and the domain, e.g. ``a***@example.in``."""
    local, _, domain = (normalised or "").partition("@")
    return f"{local[:1]}***@{domain}" if local and domain else "***"


def _subject_message(scope: str, local_id: str) -> str:
    # JSON, not "a:b:c": a scope containing ':' must never collide with another pair.
    return json.dumps(["subject", scope, local_id], separators=(",", ":"))


def subject_refs(scope: str, local_id: str) -> list[str]:
    """Every reference this person may appear under in the audit trail, current key first."""
    settings = get_settings()
    refs = [subject_ref(scope, local_id)]
    for retired in settings.AUDIT_REF_KEYS_RETIRED:
        refs.append("sr_" + _hmac(retired, _subject_message(scope, local_id))[:32])
    return refs


def subject_ref(scope: str, local_id: str) -> str:
    """A scope-specific handle for a person, for AUDIT ROWS ONLY.

    The audit table is append-only, so a plain patient id written there survives
    any later erasure. This keyed reference lets a member that holds the id find
    every event about that person, while the table cannot be read as a list of
    people, and the same id under two members gives two different references.
    """
    return "sr_" + _hmac(get_settings().AUDIT_REF_KEY, _subject_message(scope, local_id))[:32]


def key_fingerprint(key: str) -> str:
    """Short, non-secret identifier of WHICH key produced a row's values. The ``kf_`` prefix
    marks it as service-generated so the identifier guard never refuses it."""
    return "kf_" + _hmac(key, "order-network-key-fingerprint-v1")[:12]


def hash_api_key(raw: str) -> str:
    """SHA-256 of an API key for storage. API keys are high-entropy and generated
    here, so a plain hash (constant lookup time) is correct, not a password KDF."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
