"""The ABHA ADDRESS as a protected identifier (plan 06, P6-16): shared by the orders module (which never imports
``app.abdm``, P6-1) and the ABDM connector (``app.abdm.abha_ids`` re-exports it).

★ ``ABHA_ADDRESS_SHAPE`` is PROVISIONAL: 3–32 characters before the ``@`` (lower-case letters, digits, dot, underscore;
  first a letter or digit), then ``@abdm`` or ``@sbx``. The M1 address page's exact length rules were not re-read (no
  network access, ledger Ruling G0-1); Part B (B3) confirms them. A local part of 12 or more digits only is refused
  (it is Aadhaar-shaped; product rule 7 — review round 1).
"""

from __future__ import annotations

import re

from app.security import crypto

ABHA_ADDRESS_SHAPE = re.compile(r"[a-z0-9][a-z0-9._]{2,31}@(abdm|sbx)")


def normalise(raw: str) -> str:
    value = (raw or "").strip().lower()
    if not ABHA_ADDRESS_SHAPE.fullmatch(value):
        raise ValueError("not an ABHA address (name@abdm or name@sbx)")
    local = value.partition("@")[0]
    if local.isdigit() and len(local) >= 12:
        # Review round 1 (security minor M-9, product rule 7): a 12-digit local part is Aadhaar-shaped — never stored.
        raise ValueError("an ABHA address is never a 12-or-more-digit number")
    return value


def mask(addr: str) -> str:
    local, _, domain = addr.partition("@")
    return f"{local[:1]}{'*' * (len(local) - 1)}@{domain}"


def protect(raw: str) -> tuple[str, str, str]:
    """(digest, encrypted, mask) of the normalised address."""
    value = normalise(raw)
    return crypto.lookup_digest(value, purpose="abha_address"), crypto.encrypt(value), mask(value)


def digests(raw: str) -> list[str]:
    """Every digest the (normalised) address may be stored under — for READS."""
    return crypto.lookup_digests(normalise(raw), purpose="abha_address")
