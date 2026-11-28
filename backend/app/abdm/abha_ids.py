"""ABHA number and ABHA address helpers (research §2.3, §4.3, §4.14; P6-16, P6-35).

★ The ABHA number is RSA-encrypted for ABDM WITH DASHES: ``91-1234-5678-9015``.
★ ``luhn_valid`` sits next to the Verhoeff check (``app/security/verhoeff.py``). ABDM v3 says ABHA numbers use Luhn;
  the stored ``abha_checksum_valid`` stays Verhoeff and warn-only until Part B (B3) sees real sandbox numbers.
★ The ABHA address is protected exactly like the number: keyed digest (purpose ``abha_address``) + encrypted value +
  mask. ``ABHA_ADDRESS_SHAPE`` is PROVISIONAL (3–32 characters before the ``@``, lower-case letters, digits, dot and
  underscore, starting with a letter or digit; ``@abdm`` or ``@sbx``) — the M1 address page's exact length rules were
  not re-read (no network access, ledger Ruling G0-1); B3 confirms them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.security import crypto

ABHA_ADDRESS_SHAPE = re.compile(r"[a-z0-9][a-z0-9._]{2,31}@(abdm|sbx)")
_DIGITS = re.compile(r"[0-9]{14}")


def _digits(raw: str) -> str:
    return re.sub(r"[\s-]", "", raw or "")


def format_abha_number(digits: str) -> str:
    d = _digits(digits)
    if not _DIGITS.fullmatch(d):
        raise ValueError("an ABHA number has exactly 14 digits")
    return f"{d[:2]}-{d[2:6]}-{d[6:10]}-{d[10:]}"


def luhn_valid(digits: str) -> bool:
    if not digits or not digits.isdigit() or not digits.isascii():
        return False
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            d -= 9 if d > 9 else 0
        total += d
    return total % 10 == 0


def normalise_abha_address(raw: str) -> str:
    value = (raw or "").strip().lower()
    if not ABHA_ADDRESS_SHAPE.fullmatch(value):
        raise ValueError("not an ABHA address (name@abdm or name@sbx)")
    return value


def mask_abha_address(addr: str) -> str:
    local, _, domain = addr.partition("@")
    return f"{local[:1]}{'*' * (len(local) - 1)}@{domain}"


@dataclass(frozen=True)
class ProtectedAddress:
    digest: str
    encrypted: str
    mask: str


def protect_abha_address(addr: str) -> ProtectedAddress:
    value = normalise_abha_address(addr)
    return ProtectedAddress(crypto.lookup_digest(value, purpose="abha_address"), crypto.encrypt(value),
                            mask_abha_address(value))


def address_digests(addr: str) -> list[str]:
    """Every digest a (normalised) address may be stored under — for READS."""
    return crypto.lookup_digests(normalise_abha_address(addr), purpose="abha_address")
