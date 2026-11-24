# Copied unchanged from online-clinic/abha-identity-service/app/verhoeff.py (2026-11-23).
# Note: the docstrings below mention that service's ABHA_CHECKSUM_POLICY setting and identity rows;
# neither exists here yet. In this project the module is used by the identifier guard
# (app/security/identifiers.py) and will be used for ABHA numbers in plan 02/06.
"""Verhoeff check-digit validation for 14-digit ABHA numbers.

ABHA numbers are 14 digits and carry a trailing check digit computed with the
Verhoeff algorithm — the same scheme Aadhaar uses. Verhoeff catches every
single-digit error and every adjacent transposition, which are the two mistakes
a human makes reading a number off a card at a registration desk.

★ THIS IMPLEMENTATION HAS NEVER BEEN RUN AGAINST A REAL ABDM-ISSUED NUMBER.

  It is written from the published algorithm and its self-tests below prove it
  is internally consistent — that it accepts numbers it computes check digits
  for, and rejects single-digit and transposition errors. That is a proof of the
  ALGORITHM, not a proof that ABDM uses exactly this scheme for ABHA.

  Which is precisely why ``ABHA_CHECKSUM_POLICY`` defaults to "warn". The result
  is recorded on every identity row so the question can be settled with data the
  day sandbox access exists: if real numbers are failing, the implementation is
  wrong and no patient was ever turned away. Enforce on evidence.

No dependencies. Deliberately: this module is the most portable thing here and
should stay copy-pasteable into any product that needs it.
"""

from __future__ import annotations

# Multiplication table for the dihedral group D5.
_D = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 2, 3, 4, 0, 6, 7, 8, 9, 5),
    (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7),
    (4, 0, 1, 2, 3, 9, 5, 6, 7, 8),
    (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2),
    (7, 6, 5, 9, 8, 2, 1, 0, 4, 3),
    (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)

# Permutation table, applied by position.
_P = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
    (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7),
    (9, 4, 5, 3, 1, 2, 6, 8, 7, 0),
    (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5),
    (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)

# Multiplicative inverse within D5.
_INV = (0, 4, 3, 2, 1, 5, 6, 7, 8, 9)

ABHA_DIGIT_LENGTH = 14


def normalise(raw: str) -> str:
    """Strip the separators people actually type: 91-2345-6789-0123, spaces.

    Returns digits only. Does NOT validate length — callers decide what to do
    with something that is not 14 digits, because "too short" and "failed
    checksum" are different errors and deserve different messages.
    """
    if not raw:
        return ""
    # ★★ ASCII ONLY, and this is not pedantry.
    #
    #    `str.isdigit()` is True for Arabic-Indic (٠-٩), Devanagari (०-९) and
    #    other decimal forms, and `int()` accepts them — so an ABHA typed on an
    #    Arabic keyboard survived normalisation, passed the checksum, and was
    #    HMAC'd as a DIFFERENT STRING from the same number in ASCII. The result
    #    is two identity rows for one person and a deduplication service that
    #    is blind to the very case it exists for: the links split in half and
    #    resolve() reports no duplicates.
    #
    #    Superscript digits are worse still: `"²".isdigit()` is True but
    #    `int("²")` raises, so they passed normalise() and then crashed inside
    #    is_valid().
    #
    #    This is the failure the module docstrings call "a silent lookup miss",
    #    arriving through a route nobody looked at.
    return "".join(ch for ch in raw if "0" <= ch <= "9")


def is_valid(digits: str) -> bool:
    """True when ``digits`` carries a correct trailing Verhoeff check digit.

    Non-digit input and empty strings are False rather than an exception: this
    is called on user-entered text and a validator that raises on bad input
    just moves the error handling somewhere less convenient.
    """
    # Same ASCII restriction as normalise(): isdigit() would accept non-ASCII
    # decimals that int() below may or may not handle.
    if not digits or not all("0" <= ch <= "9" for ch in digits):
        return False
    checksum = 0
    # The check digit is the LAST digit, so iterate from the right.
    for position, char in enumerate(reversed(digits)):
        checksum = _D[checksum][_P[position % 8][int(char)]]
    return checksum == 0


def check_digit(payload: str) -> str:
    """Compute the check digit for a payload that does not yet carry one.

    Used only by tests and by fixture generation — this service never mints
    ABHA numbers, ABDM does. It exists so the tests can build valid numbers
    without hard-coding a real person's identifier into the repository.
    """
    if not payload or not all("0" <= ch <= "9" for ch in payload):
        raise ValueError("payload must be ASCII digits")
    checksum = 0
    for position, char in enumerate(reversed(payload)):
        checksum = _D[checksum][_P[(position + 1) % 8][int(char)]]
    return str(_INV[checksum])


def describe(raw: str) -> tuple[str, bool, str | None]:
    """Normalise and check in one call.

    Returns ``(digits, checksum_ok, structural_error)`` where
    ``structural_error`` is a human-readable reason the value cannot be an ABHA
    number at all — wrong length, no digits — as distinct from a checksum
    failure, which is reported through ``checksum_ok``.

    Keeping those separate matters at the desk: "that is 13 digits, check the
    card again" is actionable, and "checksum failed" is not.
    """
    digits = normalise(raw)
    if not digits:
        return digits, False, "No digits found"
    if len(digits) != ABHA_DIGIT_LENGTH:
        return digits, False, f"Expected {ABHA_DIGIT_LENGTH} digits, found {len(digits)}"
    return digits, is_valid(digits), None
