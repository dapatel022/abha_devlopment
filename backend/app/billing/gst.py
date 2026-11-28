"""GST rules for the network's invoices to labs (plan 07, P7-14, P7-20; accountant questions Q-A1..Q-A6).

★ STATE CODES (CLAUDE.md rule 15 — checked, not guessed). Source: the GST Network's official e-invoice master
  "State Code / State Name" at https://einvoice1.gst.gov.in/Others/MasterCodes (read 2026-11-28): 01 Jammu and Kashmir
  … 38 Ladakh; there is no 28 (the pre-2014 Andhra Pradesh code; Andhra Pradesh is 37). The master still lists 25
  "Daman and Diu" and 26 "Dadra and Nagar Haveli": the two were merged into one union territory on 26 January 2020 and
  the merged UT uses 26, so ``IndianState.DH`` is 26 and an older GSTIN beginning 25 is read as DH too. 96/97/99
  (other territory / other countries) are not states and are refused.
★ GSTIN = 2-digit state code + 10-character PAN + entity number + 'Z' + check character. The check character is the
  GSTN's mod-36 checksum over the first 14 characters (alphabet 0-9A-Z; factor 1 at even positions, 2 at odd; sum of
  ``p // 36 + p % 36``; check = alphabet[(36 - sum % 36) % 36]).
★ PLACE OF SUPPLY (B2B services, IGST Act s.12(2)): the state of the recipient's GSTIN, else the recipient's address
  state. Same state as the supplier → CGST + SGST at half the rate each; otherwise IGST. Each head is rounded half-up to
  the paisa on its own, so CGST + SGST can be 1 paisa more than IGST would be (Q-A4).
★ An unregistered supplier (no GSTIN) charges and shows no GST at all.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.billing.money import tax_paise
from app.india import IndianState

GST_STATE_CODE: dict[IndianState, str] = {
    IndianState.JK: "01", IndianState.HP: "02", IndianState.PB: "03", IndianState.CH: "04", IndianState.UK: "05",
    IndianState.HR: "06", IndianState.DL: "07", IndianState.RJ: "08", IndianState.UP: "09", IndianState.BR: "10",
    IndianState.SK: "11", IndianState.AR: "12", IndianState.NL: "13", IndianState.MN: "14", IndianState.MZ: "15",
    IndianState.TR: "16", IndianState.ML: "17", IndianState.AS: "18", IndianState.WB: "19", IndianState.JH: "20",
    IndianState.OD: "21", IndianState.CG: "22", IndianState.MP: "23", IndianState.GJ: "24", IndianState.DH: "26",
    IndianState.MH: "27", IndianState.KA: "29", IndianState.GA: "30", IndianState.LD: "31", IndianState.KL: "32",
    IndianState.TN: "33", IndianState.PY: "34", IndianState.AN: "35", IndianState.TS: "36", IndianState.AP: "37",
    IndianState.LA: "38",
}
#: The inverse, plus the pre-2020 Daman and Diu code (merged into DH, see the module docstring).
STATE_FOR_GST_CODE: dict[str, IndianState] = {code: state for state, code in GST_STATE_CODE.items()} | {
    "25": IndianState.DH}

GSTIN_SHAPE = re.compile(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]")   # fullmatch only (DONT-DO #11)
_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def _check_character(first14: str) -> str:
    total = 0
    for position, char in enumerate(first14):
        product = _ALPHABET.index(char) * (1 if position % 2 == 0 else 2)
        total += product // 36 + product % 36
    return _ALPHABET[(36 - total % 36) % 36]


def gstin_valid(value: str) -> bool:
    if not isinstance(value, str) or GSTIN_SHAPE.fullmatch(value) is None:
        return False
    if value[:2] not in STATE_FOR_GST_CODE:
        return False
    return _check_character(value[:14]) == value[14]


def gstin_state(value: str) -> IndianState:
    if not gstin_valid(value):
        raise ValueError("not a valid GSTIN")
    return STATE_FOR_GST_CODE[value[:2]]


def place_of_supply(recipient_gstin: str | None, recipient_state: IndianState) -> IndianState:
    return gstin_state(recipient_gstin) if recipient_gstin else IndianState(recipient_state)


@dataclass(frozen=True)
class TaxSplit:
    place_of_supply: IndianState | None
    cgst_rate_bp: int
    cgst_paise: int
    sgst_rate_bp: int
    sgst_paise: int
    igst_rate_bp: int
    igst_paise: int

    @property
    def tax_paise(self) -> int:
        return self.cgst_paise + self.sgst_paise + self.igst_paise


NO_TAX = TaxSplit(None, 0, 0, 0, 0, 0, 0)


def split_tax(taxable_paise: int, *, rate_bp: int, supplier_gstin: str | None, supplier_state: IndianState | None,
              recipient_gstin: str | None, recipient_state: IndianState) -> TaxSplit:
    if not supplier_gstin:
        return NO_TAX
    place = place_of_supply(recipient_gstin, recipient_state)
    supplier_home = gstin_state(supplier_gstin) if supplier_state is None else IndianState(supplier_state)
    if place == supplier_home:
        half = rate_bp // 2
        each = tax_paise(taxable_paise, half)
        return TaxSplit(place, half, each, half, each, 0, 0)
    return TaxSplit(place, 0, 0, 0, 0, rate_bp, tax_paise(taxable_paise, rate_bp))
