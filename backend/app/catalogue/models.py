"""The network test catalogue, labs' tests and prices, pincode centroids and doctors' lab shortlists (plan 03).

★ NEUTRALITY (design §5). Nothing in this module may give a lab a way to influence its position in the lab list
  beyond the three things the design allows: where it is, what it charges, and which tests it offers. The ordered
  query is in ``app/catalogue/lab_list.py``; ``tests/test_neutrality.py`` proves it.
★ Rows here are never deleted by the service (no DELETE grant): catalogue entries are RETIRED, offers WITHDRAWN,
  shortlist entries REMOVED — each with a timestamp, so history stays readable.
★ Money is integer paise. Never float.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    PrimaryKeyConstraint,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Specimen(enum.StrEnum):
    WHOLE_BLOOD = "WHOLE_BLOOD"          # EDTA / whole blood
    SERUM = "SERUM"
    PLASMA_FLUORIDE = "PLASMA_FLUORIDE"  # glucose (fluoride tube)
    PLASMA_CITRATE = "PLASMA_CITRATE"    # coagulation
    URINE = "URINE"
    STOOL = "STOOL"
    OTHER = "OTHER"


class CatalogueSource(enum.StrEnum):
    SEED = "SEED"            # from app/catalogue/data/catalogue_v<n>.json (the loader may correct it)
    OPERATOR = "OPERATOR"    # added by the operator (the loader never touches it)


class FamilyRule(enum.StrEnum):
    """Plan 05 (P5-2, owner decision OD-1): may a family app order this test with no doctor?"""
    ALLOWED = "ALLOWED"
    ADULTS_ONLY = "ADULTS_ONLY"      # refused for a patient under 18 (India's date)
    #: Review round 1 (ruling G-4): only the account holder ordering for THEMSELF (relationship SELF, an adult) —
    #: sensitive tests (pregnancy, PSA) are never ordered for a relative on the account holder's word.
    SELF_ONLY = "SELF_ONLY"
    NOT_ALLOWED = "NOT_ALLOWED"      # needs a doctor; the default for every entry the operator adds


#: Strictness order: a panel is never looser than any of its components.
FAMILY_RULE_RANK = {FamilyRule.ALLOWED: 0, FamilyRule.ADULTS_ONLY: 1, FamilyRule.SELF_ONLY: 2,
                    FamilyRule.NOT_ALLOWED: 3}


CODE_PATTERN = r"^[A-Z][A-Z0-9_]{0,19}$"
LOINC_PATTERN = r"^[0-9]{1,7}-[0-9]$"


class CatalogueTest(Base):
    """One orderable item: a single test or a panel (a set of single tests the lab prices as ONE item)."""
    __tablename__ = "catalogue_tests"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
                                          server_default=text("gen_random_uuid()"))
    #: The network code every member uses (stable; never reused).
    code: Mapped[str] = mapped_column(String(20), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    specimen: Mapped[Specimen] = mapped_column(SAEnum(Specimen, name="specimen"), nullable=False)
    #: Only a code verified against LOINC (ledger names the source); NULL rather than a guess.
    loinc_code: Mapped[str | None] = mapped_column(String(10), nullable=True)
    is_panel: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    source: Mapped[CatalogueSource] = mapped_column(SAEnum(CatalogueSource, name="catalogue_source"), nullable=False)
    seed_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: Plan 05: set by the seed for SEED entries; NOT_ALLOWED (the database default) for everything else.
    family_rule: Mapped[FamilyRule] = mapped_column(SAEnum(FamilyRule, name="family_order_rule"), nullable=False,
                                                    default=FamilyRule.NOT_ALLOWED,
                                                    server_default=text("'NOT_ALLOWED'"))
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retired_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    #: Stamped by the DATABASE (transaction start): panel items may be added only in the creating transaction
    #: (trigger, migration 0027).
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now,
                                                 onupdate=_now, server_default=text("now()"))

    __table_args__ = (
        CheckConstraint(f"code ~ '{CODE_PATTERN}'", name="ck_catalogue_tests_code"),
        CheckConstraint(f"loinc_code IS NULL OR loinc_code ~ '{LOINC_PATTERN}'", name="ck_catalogue_tests_loinc"),
        CheckConstraint("(retired_at IS NULL) = (retired_by IS NULL)", name="ck_catalogue_tests_retired_by"),
        CheckConstraint("(source = 'SEED') = (seed_version IS NOT NULL)", name="ck_catalogue_tests_seed_version"),
    )


class CataloguePanelItem(Base):
    """A panel's components. Components are single tests, never panels (enforced in the service)."""
    __tablename__ = "catalogue_panel_items"

    panel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True),
                                                ForeignKey("catalogue_tests.id", ondelete="RESTRICT"), nullable=False)
    test_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True),
                                               ForeignKey("catalogue_tests.id", ondelete="RESTRICT"), nullable=False)

    __table_args__ = (
        PrimaryKeyConstraint("panel_id", "test_id", name="pk_catalogue_panel_items"),
        CheckConstraint("panel_id <> test_id", name="ck_catalogue_panel_items_distinct"),
        Index("ix_catalogue_panel_items_test", "test_id"),
    )



PRICE_MAX_PAISE = 10_000_000  # ₹1,00,000 — anything above is a typing mistake
LAB_CODE_PATTERN = r"^[A-Za-z0-9._/-]{1,40}$"


class LabTestOffer(Base):
    """A lab offers a catalogue test at its own price (design §6). Withdrawn, never deleted."""
    __tablename__ = "lab_test_offers"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
                                          server_default=text("gen_random_uuid()"))
    lab_member_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("members.id", ondelete="RESTRICT"),
                                                     nullable=False)
    test_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("catalogue_tests.id", ondelete="RESTRICT"),
                                               nullable=False)
    #: Integer paise (₹1 = 100). Never float.
    price_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    #: The lab's own code for this test (API labs map their codes to network codes).
    lab_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now,
                                                 server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now,
                                                 onupdate=_now, server_default=text("now()"))

    __table_args__ = (
        UniqueConstraint("lab_member_id", "test_id", name="uq_lab_test_offers_lab_test"),
        CheckConstraint(f"price_paise BETWEEN 1 AND {PRICE_MAX_PAISE}", name="ck_lab_test_offers_price"),
        CheckConstraint(f"lab_code IS NULL OR lab_code ~ '{LAB_CODE_PATTERN}'", name="ck_lab_test_offers_lab_code"),
        #: One active offer per lab code within a lab (a withdrawn offer keeps its code for history).
        Index("uq_lab_test_offers_lab_code", "lab_member_id", "lab_code", unique=True,
              postgresql_where=text("lab_code IS NOT NULL AND withdrawn_at IS NULL")),
        #: The lab list: active offers by test.
        Index("ix_lab_test_offers_test_active", "test_id", "lab_member_id",
              postgresql_where=text("withdrawn_at IS NULL")),
    )


class PincodeCentroid(Base):
    """One point per pincode, from the Department of Posts directory (``app/catalogue/geo.py`` explains how)."""
    __tablename__ = "pincode_centroids"

    pincode: Mapped[str] = mapped_column(String(6), primary_key=True)
    latitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    longitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    office_count: Mapped[int] = mapped_column(Integer, nullable=False)
    #: DOP = the Department of Posts directory (data.gov.in). Nothing else is accepted.
    source: Mapped[str] = mapped_column(String(8), nullable=False)
    loaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=text("now()"))
    #: Known only by a placeholder point shared with other pincodes (round 2): coarse; the list says so.
    approximate: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    #: Withdrawn by an explicit replace-all load: no longer used to locate a patient (kept, never deleted).
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("pincode ~ '^[1-9][0-9]{5}$'", name="ck_pincode_centroids_pincode"),
        CheckConstraint("latitude BETWEEN 6 AND 37.5 AND longitude BETWEEN 68 AND 97.5",
                        name="ck_pincode_centroids_in_india"),
        CheckConstraint("office_count >= 1", name="ck_pincode_centroids_offices"),
        CheckConstraint("source IN ('DOP')", name="ck_pincode_centroids_source"),
    )


class DoctorLabShortlist(Base):
    """A doctor's personal list of labs they trust (design §5). MARKS entries in the lab list; never orders them."""
    __tablename__ = "doctor_lab_shortlist"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4,
                                          server_default=text("gen_random_uuid()"))
    clinic_member_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("members.id", ondelete="RESTRICT"), nullable=False)
    doctor_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("doctors.id", ondelete="RESTRICT"),
                                                 nullable=False)
    lab_member_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("members.id", ondelete="RESTRICT"), nullable=False)
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_now,
                                               server_default=text("now()"))
    added_by_actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    added_by: Mapped[str] = mapped_column(String(128), nullable=False)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    removed_by: Mapped[str | None] = mapped_column(String(128), nullable=True)

    __table_args__ = (
        CheckConstraint("clinic_member_id <> lab_member_id", name="ck_doctor_lab_shortlist_distinct"),
        CheckConstraint("(removed_at IS NULL) = (removed_by IS NULL)", name="ck_doctor_lab_shortlist_removed_by"),
        Index("uq_doctor_lab_shortlist_active", "doctor_id", "lab_member_id", unique=True,
              postgresql_where=text("removed_at IS NULL")),
        Index("ix_doctor_lab_shortlist_clinic", "clinic_member_id"),
    )
