"""Request and response models for the catalogue, labs' tests and prices, the lab list and the shortlist."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import Path
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.catalogue.models import CODE_PATTERN, LOINC_PATTERN, FamilyRule, Specimen
from app.members.profile import PersonName

TestCode = Annotated[str, StringConstraints(pattern=CODE_PATTERN)]
#: A catalogue code in a URL path: checked BEFORE it reaches the database (a NUL byte gave a 500 — review round 1).
PathCode = Annotated[str, Path(pattern=CODE_PATTERN, max_length=20)]
LoincCode = Annotated[str, StringConstraints(pattern=LOINC_PATTERN)]
#: The test's plain name, typed by the operator (display-safe, like a person's name).
TestName = PersonName


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CatalogueTestCreate(_In):
    code: TestCode
    name: TestName
    specimen: Specimen
    loinc_code: LoincCode | None = None
    #: Present → the entry is a panel of these single tests (at least two).
    components: Annotated[list[TestCode], Field(min_length=2, max_length=40)] | None = None


class CatalogueTestOut(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    specimen: Specimen
    loinc_code: str | None
    is_panel: bool
    components: list[str]
    retired: bool
    #: Plan 05: may a family app order it with no doctor (ALLOWED / ADULTS_ONLY / NOT_ALLOWED).
    family_rule: FamilyRule


class CataloguePage(BaseModel):
    items: list[CatalogueTestOut]
    total: int


# ---------------------------------------------------------------- labs' tests and prices

from datetime import datetime  # noqa: E402

from app.catalogue.models import LAB_CODE_PATTERN, PRICE_MAX_PAISE  # noqa: E402

#: Integer paise, strictly (no floats, no strings, no booleans): ₹450.50 is 45050.
PricePaise = Annotated[int, Field(strict=True, ge=1, le=PRICE_MAX_PAISE)]
LabCode = Annotated[str, StringConstraints(pattern=LAB_CODE_PATTERN)]


def rupees(paise: int) -> str:
    """Display string for an amount in paise: 45050 → "450.50". Exact (no float)."""
    return f"{paise // 100}.{paise % 100:02d}"


class LabTestSet(_In):
    price_paise: PricePaise
    lab_code: LabCode | None = None


class LabTestBulkItem(LabTestSet):
    code: TestCode


class LabTestBulk(_In):
    items: Annotated[list[LabTestBulkItem], Field(min_length=1, max_length=500)]
    #: True → every active offer NOT in ``items`` is withdrawn (the lab sends its whole price list).
    withdraw_missing: bool = False


class LabTestOut(BaseModel):
    code: str
    name: str
    is_panel: bool
    specimen: Specimen
    price_paise: int
    price_rupees: str
    lab_code: str | None
    active: bool
    test_retired: bool
    updated_at: datetime


class LabTestPage(BaseModel):
    items: list[LabTestOut]
    total: int


class LabTestBulkResult(BaseModel):
    created: int
    updated: int
    unchanged: int
    withdrawn: int
    reinstated: int
    items: list[LabTestOut]


# ---------------------------------------------------------------- the lab list

class LabAddress(BaseModel):
    line1: str | None
    line2: str | None
    city: str | None
    pincode: str | None


class LabPrice(BaseModel):
    code: str
    price_paise: int
    price_rupees: str


class LabHours(BaseModel):
    day: str
    opens: str
    closes: str


class LabListItem(BaseModel):
    lab_id: uuid.UUID
    name: str
    address: LabAddress
    distance_km: float
    total_price_paise: int
    total_price_rupees: str
    prices: list[LabPrice]
    #: Only when the operator checked the lab's NABL evidence (never from the number the lab typed).
    accredited: bool
    opening_hours: list[LabHours]
    #: Marked for the doctor whose shortlist was asked for; null when no doctor. NEVER changes the order.
    doctor_shortlisted: bool | None


class LabListOut(BaseModel):
    items: list[LabListItem]
    total: int
    limit: int
    offset: int
    sort: str
    radius_km: float
    tests: list[str]
    #: The pincode is known only approximately (a placeholder point in the India Post directory): distances are rough.
    location_approximate: bool = False


# ---------------------------------------------------------------- the doctor's shortlist

class ShortlistAdd(_In):
    lab_id: uuid.UUID
    #: For API keys: the clinic's key names its doctor; an EHR/EMR app names the clinic and the doctor.
    doctor_id: uuid.UUID | None = None
    clinic_id: uuid.UUID | None = None


class ShortlistEntryOut(BaseModel):
    id: uuid.UUID
    lab_id: uuid.UUID
    doctor_id: uuid.UUID
    clinic_id: uuid.UUID
    added_at: datetime


class ShortlistItem(ShortlistEntryOut):
    name: str
    #: Computed now (design §7.3 + priced tests). A shortlisted lab that cannot receive is simply not in the list.
    can_receive_orders: bool


class ShortlistPage(BaseModel):
    items: list[ShortlistItem]


class ShortlistRemoved(BaseModel):
    lab_id: uuid.UUID
    removed: bool
