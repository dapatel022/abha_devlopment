"""India reference codes used by member profiles (design §7.2: India fields, not US fields).

States and union territories: ISO 3166-2:IN codes as revised in 2023 (CG, OD, TS, UK, DH replaced
CT, OR, TG, UT, DN/DD). Medical councils: the National Medical Commission (``NMC``) or a State
Medical Council (``SMC-<state code>``).
"""

from __future__ import annotations

import enum


class IndianState(enum.StrEnum):
    AN = "AN"  # Andaman and Nicobar Islands
    AP = "AP"  # Andhra Pradesh
    AR = "AR"  # Arunachal Pradesh
    AS = "AS"  # Assam
    BR = "BR"  # Bihar
    CH = "CH"  # Chandigarh
    CG = "CG"  # Chhattisgarh
    DH = "DH"  # Dadra and Nagar Haveli and Daman and Diu
    DL = "DL"  # Delhi
    GA = "GA"  # Goa
    GJ = "GJ"  # Gujarat
    HP = "HP"  # Himachal Pradesh
    HR = "HR"  # Haryana
    JH = "JH"  # Jharkhand
    JK = "JK"  # Jammu and Kashmir
    KA = "KA"  # Karnataka
    KL = "KL"  # Kerala
    LA = "LA"  # Ladakh
    LD = "LD"  # Lakshadweep
    MH = "MH"  # Maharashtra
    ML = "ML"  # Meghalaya
    MN = "MN"  # Manipur
    MP = "MP"  # Madhya Pradesh
    MZ = "MZ"  # Mizoram
    NL = "NL"  # Nagaland
    OD = "OD"  # Odisha
    PB = "PB"  # Punjab
    PY = "PY"  # Puducherry
    RJ = "RJ"  # Rajasthan
    SK = "SK"  # Sikkim
    TN = "TN"  # Tamil Nadu
    TR = "TR"  # Tripura
    TS = "TS"  # Telangana
    UK = "UK"  # Uttarakhand
    UP = "UP"  # Uttar Pradesh
    WB = "WB"  # West Bengal


COUNCILS: frozenset[str] = frozenset({"NMC", *(f"SMC-{state.value}" for state in IndianState)})

#: India's bounding box, generously rounded (a lab location outside it is a typing mistake).
LATITUDE_RANGE = (6.0, 37.5)
LONGITUDE_RANGE = (68.0, 97.5)
