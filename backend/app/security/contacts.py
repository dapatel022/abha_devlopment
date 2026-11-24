"""Protected contact values: phone numbers and email addresses.

★ NEVER STORED PLAIN. Each value is stored as three columns plus the row's key fingerprints:
    <prefix>_digest     keyed HMAC (crypto.lookup_digest) — the ONLY thing lookups compare
    <prefix>_encrypted  Fernet ciphertext — read back only to send a message or show it
    <prefix>_mask       ``******3210`` / ``a***@example.in`` — what screens show
    hmac_key_fp, enc_key_fp  which keys produced the row (app/security/rotation.py converts
                             rows whose fingerprints differ from the current keys)
  A row's protected values are always written together under the CURRENT keys, so one pair of
  fingerprints describes all of them.

★ LOOKUPS during a key rotation use ``phone_digests`` / ``email_digests`` (current + previous key).

★ Ruling P-11: phone numbers are Indian mobiles only (they must receive SMS OTPs), stored as
  ``+91`` followed by 10 digits. Ruling P-12: emails are protected exactly like phones.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.config import get_settings
from app.security import crypto

_PHONE_SEPARATORS = re.compile(r"[\s\-().]")
_MOBILE = re.compile(r"[6-9][0-9]{9}")
_EMAIL = re.compile(r"[a-z0-9._%+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}")


def normalise_phone(raw: str) -> str:
    """``"+91 98765 43210"`` / ``"098765-43210"`` → ``"+919876543210"``; anything else → ValueError."""
    value = (raw or "").strip()
    if not value.isascii():
        raise ValueError("phone number must use the digits 0-9")
    digits = _PHONE_SEPARATORS.sub("", value)
    if digits.startswith("+91"):
        digits = digits[3:]
    elif len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if not _MOBILE.fullmatch(digits):
        raise ValueError("an Indian mobile number of 10 digits starting 6-9 is required")
    return "+91" + digits


def normalise_email(raw: str) -> str:
    value = (raw or "").strip().lower()
    if len(value) > 254 or not _EMAIL.fullmatch(value):
        raise ValueError("not a valid email address")
    return value


@dataclass(frozen=True)
class Protected:
    digest: str
    encrypted: str
    mask: str


def protect_phone(normalised: str) -> Protected:
    return Protected(crypto.lookup_digest(normalised, purpose="phone"), crypto.encrypt(normalised),
                     crypto.mask_phone(normalised))


def protect_email(normalised: str) -> Protected:
    return Protected(crypto.lookup_digest(normalised, purpose="email"), crypto.encrypt(normalised),
                     crypto.mask_email(normalised))


def phone_digests(normalised: str) -> list[str]:
    return crypto.lookup_digests(normalised, purpose="phone")


def email_digests(normalised: str) -> list[str]:
    return crypto.lookup_digests(normalised, purpose="email")


def current_fingerprints() -> tuple[str, str]:
    """``(hmac_key_fp, enc_key_fp)`` of the keys every new write uses."""
    s = get_settings()
    return crypto.key_fingerprint(s.PII_HMAC_KEY), crypto.key_fingerprint(s.PII_ENCRYPTION_KEY)


def protect(normalised: str, channel_kind: str) -> Protected:
    """``channel_kind`` is "phone" or "email"."""
    return protect_phone(normalised) if channel_kind == "phone" else protect_email(normalised)
