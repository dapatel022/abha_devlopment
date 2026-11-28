"""ABHA number and ABHA address helpers (research §2.3, §4.3, §4.14; P6-16, P6-35).

★ The ABHA number is RSA-encrypted for ABDM WITH DASHES: ``91-1234-5678-9015``.
★ ``luhn_valid`` sits next to the Verhoeff check (``app/security/verhoeff.py``). ABDM v3 says ABHA numbers use Luhn;
  the stored ``abha_checksum_valid`` stays Verhoeff and warn-only until Part B (B3) sees real sandbox numbers.
★ The ABHA address is protected exactly like the number: keyed digest (purpose ``abha_address``) + encrypted value +
  mask — the rules live in ``app.security.abha_address`` (shared with the orders module) and are re-exported here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.security.abha_address import ABHA_ADDRESS_SHAPE, digests, mask, normalise, protect

__all__ = ["ABHA_ADDRESS_SHAPE", "ProtectedAddress", "address_digests", "format_abha_number", "luhn_valid",
           "mask_abha_address", "normalise_abha_address", "protect_abha_address"]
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
    return normalise(raw)


def mask_abha_address(addr: str) -> str:
    return mask(addr)


@dataclass(frozen=True)
class ProtectedAddress:
    digest: str
    encrypted: str
    mask: str


def protect_abha_address(addr: str) -> ProtectedAddress:
    return ProtectedAddress(*protect(addr))


def address_digests(addr: str) -> list[str]:
    return digests(addr)
