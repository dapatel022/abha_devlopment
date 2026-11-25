"""India member profiles (design §7.2): request/response shapes, completeness and identity rules.

★ IDENTITY-BEARING FIELDS. The operator's approval describes specific details (name, address, pincode,
  location, registrations). Changing one of them after approval sets a RE-VERIFICATION marker (review round 1,
  V-C1): the member keeps its approval for existing work, but new business waits for the operator's re-check.
  A new webhook URL / ABDM client id is held as pending and also sets the marker (review round 2).
"""

from __future__ import annotations

import ipaddress
import re
import socket
import uuid
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.config import get_settings
from app.india import COUNCILS, LATITUDE_RANGE, LONGITUDE_RANGE, IndianState
from app.members.models import (
    AppKind,
    Channel,
    Doctor,
    EvidenceKind,
    EvidenceSource,
    Member,
    MemberKind,
    VerificationStatus,
)
from app.members.schemas import _PRINTABLE, LegalName, _display_safe

Text200 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=200, pattern=_PRINTABLE),
                    AfterValidator(_display_safe)]
Text100 = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=100, pattern=_PRINTABLE),
                    AfterValidator(_display_safe)]
PersonName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120,
                                              pattern=_PRINTABLE), AfterValidator(_display_safe)]
Pincode = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{5}$")]
HfrId = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^IN[0-9]{10}$")]
RegistrationNumber = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9/._ -]{2,50}$")]
NablNumber = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9/-]{2,30}$")]
AbdmClientId = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9_.-]{2,100}$")]
HHMM = Annotated[str, StringConstraints(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]
Day = Literal["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
_SEPARATORS = re.compile(r"[\s-]")


def _hpr_digits(value: object) -> object:
    return _SEPARATORS.sub("", value) if isinstance(value, str) else value


HprId = Annotated[str, BeforeValidator(_hpr_digits), StringConstraints(pattern=r"^[0-9]{14}$")]


_NUMERIC_HOST = re.compile(r"[0-9a-fx.]+", re.IGNORECASE)
#: IPv6 ranges that carry an IPv4 address inside (NAT64, IPv4-compatible, IPv4-mapped, 6to4, local NAT64) or are
#: otherwise not a real destination; Python's ``is_global`` calls some of them global (review round 3, R3-4).
_EMBEDDING_V6 = tuple(ipaddress.ip_network(n) for n in (
    "64:ff9b::/96", "64:ff9b:1::/48", "::/96", "::ffff:0:0/96", "2002::/16", "2001::/32"))


#: Names reserved for private networks: they never resolve on the public internet (RFC 6761/6762/8375, ICANN .internal).
_RESERVED_INTERNAL_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa", ".lan", ".intranet", ".corp")


def _normalised_host(host: str) -> str | None:
    """The host as a resolver/HTTP client will see it: brackets and a trailing dot removed, lower case, and
    Unicode turned into ASCII by IDNA (``127。0。0。1`` → ``127.0.0.1``, fullwidth digits → digits). None if it
    cannot be encoded (an invalid name): refused."""
    host = host.strip("[]").rstrip(".").lower()
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    try:
        return host.encode("idna").decode("ascii").rstrip(".").lower()
    except UnicodeError:
        return None


def _internal_host(host: str) -> bool:
    """IP literals in any spelling a resolver accepts (decimal ``2130706433``, hex ``0x7f.0.0.1``, octal
    ``0177.0.0.1``, short ``127.1``, ``0``, Unicode dots and digits), a trailing dot, IPv6 forms that embed an IPv4
    address, and anything not globally routable (private, loopback, link-local, CGNAT 100.64/10, multicast,
    reserved). DNS names that RESOLVE to such addresses are plan 04's delivery-time check."""
    normal = _normalised_host(host)
    if normal is None:
        return True
    if normal == "localhost" or normal.endswith(_RESERVED_INTERNAL_SUFFIXES):
        return True
    ip = None
    try:
        ip = ipaddress.ip_address(normal)
    except ValueError:
        if _NUMERIC_HOST.fullmatch(normal) and any(ch.isdigit() for ch in normal):
            try:
                ip = ipaddress.ip_address(socket.inet_aton(normal))
            except OSError:
                return False  # not an IP literal in any form (e.g. "face1.be"): a DNS name
    if ip is None:
        return False
    if ip.version == 6 and any(ip in net for net in _EMBEDDING_V6):
        return True
    return not ip.is_global or ip.is_multicast


def _webhook(value: str) -> str:
    """https only; plain http only to this machine in local/test (the ecosystem simulators). Outside
    local/test, internal addresses written as IP literals or ``localhost`` are refused (review round 1).
    Plan 04 must re-check the RESOLVED address at delivery time (DNS can point anywhere)."""
    parts = urlsplit(value)
    if parts.username or parts.password or not parts.hostname:
        raise ValueError("must be an https URL without credentials")
    local = get_settings().ENVIRONMENT in ("local", "test")
    if not local and _internal_host(parts.hostname):
        raise ValueError("must not point at an internal address")
    if parts.scheme == "https":
        return value
    if (parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1")
            and get_settings().ENVIRONMENT in ("local", "test")):
        return value
    raise ValueError("must be an https URL")


WebhookUrl = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500), AfterValidator(_webhook)]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AddressIn(_In):
    line1: Text200
    line2: Text200 | None = None
    city: Text100
    district: Text100 | None = None
    state: IndianState
    pincode: Pincode


class CeRegistration(_In):
    number: RegistrationNumber
    state: IndianState


class Location(_In):
    latitude: float = Field(ge=LATITUDE_RANGE[0], le=LATITUDE_RANGE[1])
    longitude: float = Field(ge=LONGITUDE_RANGE[0], le=LONGITUDE_RANGE[1])


class OpeningSlot(_In):
    day: Day
    opens: HHMM
    closes: HHMM

    @model_validator(mode="after")
    def _opens_before_closes(self) -> OpeningSlot:
        if self.opens >= self.closes:
            raise ValueError("opens must be before closes")
        return self


OpeningHours = Annotated[list[OpeningSlot], Field(min_length=1, max_length=14)]

#: Fields a PATCH may never set to null (they are required once present).
_NOT_NULLABLE = ("legal_name", "address", "ce_registration", "location", "opening_hours", "app_kind", "webhook_url")


class ProfileUpdate(_In):
    """PATCH /members/me — every field optional; only the fields sent are changed."""
    legal_name: LegalName | None = None
    address: AddressIn | None = None
    hfr_id: HfrId | None = None
    ce_registration: CeRegistration | None = None
    location: Location | None = None
    opening_hours: OpeningHours | None = None
    nabl_number: NablNumber | None = None
    app_kind: AppKind | None = None
    webhook_url: WebhookUrl | None = None
    abdm_client_id: AbdmClientId | None = None

    @field_validator(*_NOT_NULLABLE)
    @classmethod
    def _not_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("may be changed but not removed")
        return value


#: Which request fields each kind of member may set.
KIND_FIELDS: dict[MemberKind, frozenset[str]] = {
    # Plan 04A: clinics and labs with their own software receive order webhooks too.
    MemberKind.CLINIC: frozenset({"legal_name", "address", "hfr_id", "webhook_url"}),
    MemberKind.LAB: frozenset({"legal_name", "address", "hfr_id", "ce_registration", "location", "opening_hours",
                               "nabl_number", "webhook_url"}),
    MemberKind.APP: frozenset({"legal_name", "address", "app_kind", "webhook_url", "abdm_client_id"}),
}

#: Profile field codes (app.payloads.FieldCode) whose change after approval needs the operator again
#: (ruling P-10 as amended in review round 1, V-C1: the member keeps its approval for EXISTING work and
#: only new business waits). ``location`` and ``pincode`` decide list order (§5, V-I1).
IDENTITY_FIELDS = frozenset({"legal_name", "address_line1", "city", "district", "state", "pincode",
                             "ce_registration_number", "ce_registration_state", "app_kind", "location"})
#: Plan 04A round 1 (I1): hfr_id, nabl_number and address_line2 are no longer identity — they are HELD for the operator
#: (``members.pending_changes``) without blocking business; see ``members.service._hold_reviewed_fields``.
#: Where order and result data goes. A change to an APPROVED app is HELD as pending; the approved value
#: keeps being used until the operator approves the new one (V-C1; replaces ruling P-14).
HELD_FOR_APPROVAL = ("webhook_url", "abdm_client_id")

#: Column → field code; latitude/longitude are one code ("location").
_COLUMN_CODES = (("legal_name", "legal_name"), ("address_line1", "address_line1"), ("address_line2", "address_line2"),
                 ("city", "city"), ("district", "district"), ("state", "state"), ("pincode", "pincode"),
                 ("hfr_id", "hfr_id"), ("ce_registration_number", "ce_registration_number"),
                 ("ce_registration_state", "ce_registration_state"), ("latitude", "location"),
                 ("longitude", "location"), ("opening_hours", "opening_hours"), ("nabl_number", "nabl_number"),
                 ("app_kind", "app_kind"), ("webhook_url", "webhook_url"), ("abdm_client_id", "abdm_client_id"))


def free_text_values(update: ProfileUpdate) -> list[tuple[str, str]]:
    """``(field, value)`` pairs typed by a person, for the identifier guard."""
    pairs: list[tuple[str, str]] = []
    if update.legal_name:
        pairs.append(("legal_name", update.legal_name))
    if update.address:
        for name in ("line1", "line2", "city", "district"):
            value = getattr(update.address, name)
            if value:
                pairs.append((f"address.{name}", value))
    return pairs


def apply_update(member: Member, update: ProfileUpdate) -> list[str]:
    """Write the sent fields onto the member; return the changed field codes, in a stable order."""
    before = {column: getattr(member, column) for column, _ in _COLUMN_CODES}
    sent = update.model_fields_set
    if "legal_name" in sent:
        member.legal_name = update.legal_name
    if "address" in sent:
        a = update.address
        member.address_line1, member.address_line2, member.city = a.line1, a.line2, a.city
        member.district, member.state, member.pincode = a.district, a.state.value, a.pincode
    if "hfr_id" in sent:
        member.hfr_id = update.hfr_id
    if "ce_registration" in sent:
        member.ce_registration_number = update.ce_registration.number
        member.ce_registration_state = update.ce_registration.state.value
    if "location" in sent:
        from decimal import Decimal
        member.latitude = Decimal(str(round(update.location.latitude, 6))).quantize(Decimal("0.000001"))
        member.longitude = Decimal(str(round(update.location.longitude, 6))).quantize(Decimal("0.000001"))
    if "opening_hours" in sent:
        member.opening_hours = [slot.model_dump() for slot in update.opening_hours]
    if "nabl_number" in sent:
        member.nabl_number = update.nabl_number
    if "app_kind" in sent:
        member.app_kind = update.app_kind
    if "webhook_url" in sent:
        member.webhook_url = update.webhook_url
    if "abdm_client_id" in sent:
        member.abdm_client_id = update.abdm_client_id
    changed: list[str] = []
    for column, code in _COLUMN_CODES:
        if getattr(member, column) != before[column] and code not in changed:
            changed.append(code)
    return changed


def missing_fields(member: Member, active_doctors: int) -> list[str]:
    """What still stops the operator from approving (design §7.2 required fields)."""
    missing: list[str] = []
    if member.kind in (MemberKind.CLINIC, MemberKind.LAB):
        missing += [f for f in ("address_line1", "city", "state", "pincode") if not getattr(member, f)]
    if member.kind == MemberKind.LAB:
        missing += [f for f in ("ce_registration_number", "ce_registration_state") if not getattr(member, f)]
        if member.latitude is None or member.longitude is None:
            missing.append("location")
        if not member.opening_hours:
            missing.append("opening_hours")
    if member.kind == MemberKind.CLINIC and active_doctors == 0:
        missing.append("doctors")
    if member.kind == MemberKind.APP:
        missing += [f for f in ("app_kind", "webhook_url") if not getattr(member, f)]
    return missing


# =========================================================================== responses


class AddressOut(BaseModel):
    line1: str
    line2: str | None
    city: str
    district: str | None
    state: str
    pincode: str


class ContactOut(BaseModel):
    channel: Channel
    phone_mask: str | None
    email_mask: str | None


class MemberProfileOut(BaseModel):
    id: uuid.UUID
    kind: MemberKind
    legal_name: str
    verification_status: VerificationStatus
    verified_at: datetime | None
    suspended: bool
    suspension_reason: str | None
    reverification_required: bool
    reverification_fields: list[str]
    channel_confirmed: bool
    contact: ContactOut | None
    address: AddressOut | None
    hfr_id: str | None
    ce_registration: CeRegistration | None = None
    location: Location | None = None
    opening_hours: list[OpeningSlot] | None = None
    nabl_number: str | None = None
    nabl_verified: bool | None = None
    accepting_orders: bool | None = None
    #: CLINIC only (plan 04A round 2): do all the clinic's doctors see all its orders?
    doctors_see_all_clinic_orders: bool | None = None
    app_kind: AppKind | None = None
    webhook_url: str | None = None
    pending_webhook_url: str | None = None
    abdm_client_id: str | None = None
    pending_abdm_client_id: str | None = None
    #: Held for the operator (round 1, I1): field name → the value waiting to be applied.
    pending_changes: dict | None = None
    missing_fields: list[str]
    created_at: datetime

    @classmethod
    def of(cls, m: Member, active_doctors: int) -> MemberProfileOut:
        lab, app = m.kind == MemberKind.LAB, m.kind == MemberKind.APP
        return cls(
            id=m.id, kind=m.kind, legal_name=m.legal_name, verification_status=m.verification_status,
            verified_at=m.verified_at, suspended=m.suspended_at is not None,
            suspension_reason=m.suspension_reason.value if m.suspension_reason else None,
            reverification_required=m.reverification_required_at is not None,
            reverification_fields=list(m.reverification_fields or []),
            channel_confirmed=m.channel_confirmed_at is not None,
            contact=ContactOut(channel=m.contact_channel, phone_mask=m.contact_phone_mask,
                               email_mask=m.contact_email_mask) if m.contact_channel else None,
            address=AddressOut(line1=m.address_line1, line2=m.address_line2, city=m.city, district=m.district,
                               state=m.state, pincode=m.pincode) if m.address_line1 else None,
            hfr_id=m.hfr_id,
            ce_registration=CeRegistration(number=m.ce_registration_number, state=m.ce_registration_state)
            if lab and m.ce_registration_number else None,
            location=Location(latitude=float(m.latitude), longitude=float(m.longitude))
            if lab and m.latitude is not None else None,
            opening_hours=[OpeningSlot(**slot) for slot in m.opening_hours] if lab and m.opening_hours else None,
            nabl_number=m.nabl_number if lab else None,
            nabl_verified=(m.nabl_verified_at is not None) if lab else None,
            accepting_orders=m.accepting_orders if lab else None,
            doctors_see_all_clinic_orders=m.doctors_see_all_clinic_orders if m.kind == MemberKind.CLINIC else None,
            app_kind=m.app_kind if app else None, webhook_url=m.webhook_url,
            pending_webhook_url=m.pending_webhook_url,
            abdm_client_id=m.abdm_client_id if app else None,
            pending_abdm_client_id=m.pending_abdm_client_id if app else None,
            pending_changes=m.pending_changes,
            missing_fields=missing_fields(m, active_doctors), created_at=m.created_at,
        )


# =========================================================================== doctors and evidence


def _council(value: str) -> str:
    if value not in COUNCILS:
        raise ValueError("must be NMC or SMC-<state code>")
    return value


class DoctorCreate(_In):
    full_name: PersonName
    council: Annotated[str, AfterValidator(_council)]
    registration_number: RegistrationNumber
    hpr_id: HprId | None = None


class DoctorOut(BaseModel):
    id: uuid.UUID
    full_name: str
    council: str
    registration_number: str
    hpr_id: str | None
    verification_status: VerificationStatus
    is_active: bool
    has_login: bool
    created_at: datetime

    @classmethod
    def of(cls, d: Doctor) -> DoctorOut:
        return cls(id=d.id, full_name=d.full_name, council=d.council, registration_number=d.registration_number,
                   hpr_id=d.hpr_id, verification_status=d.verification_status, is_active=d.is_active,
                   has_login=d.user_id is not None, created_at=d.created_at)


DocumentName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200,
                                                pattern=_PRINTABLE), AfterValidator(_display_safe)]


class EvidenceCreate(_In):
    kind: EvidenceKind
    doctor_id: uuid.UUID | None = None
    document_name: DocumentName
    content_type: Literal["application/pdf", "image/jpeg", "image/png"]
    size_bytes: int = Field(ge=1, le=20_000_000)
    sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")] | None = None


class EvidenceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    kind: EvidenceKind
    doctor_id: uuid.UUID | None
    document_name: str
    content_type: str
    size_bytes: int
    sha256: str | None
    #: MEMBER = supplied by the member itself; OPERATOR = recorded by the operator (e.g. a registry lookup).
    source: EvidenceSource
    added_by_actor_type: str
    created_at: datetime


class AdminMemberView(BaseModel):
    profile: MemberProfileOut
    #: Name this in a verification decision: a decision on details the operator did not see is refused.
    profile_version: int
    eligibility: dict
    verification_note: str | None
    nominated_by_member_id: uuid.UUID | None
    doctors: list[DoctorOut]
    evidence: list[EvidenceOut]


# =========================================================================== verification and eligibility


VerificationNote = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500,
                                                    pattern=_PRINTABLE), AfterValidator(_display_safe)]


class VerificationDecision(_In):
    decision: Literal["APPROVE", "REJECT"]
    #: What the operator checked (approval) or why it refused. Stored on the row, never in the audit trail.
    note: VerificationNote
    evidence_ids: Annotated[list[uuid.UUID], Field(max_length=20)] = []
    #: The ``profile_version`` the operator was looking at (review round 1, D-I4).
    profile_version: int = Field(ge=1)


class NablVerification(_In):
    evidence_ids: Annotated[list[uuid.UUID], Field(min_length=1, max_length=20)]
    profile_version: int = Field(ge=1)


class SuspendRequest(_In):
    reason: Literal["REGISTRATION_LAPSED", "COMPLAINT", "NON_PAYMENT", "OPERATOR_REVIEW", "OTHER"]


class AcceptingOrders(_In):
    accepting: bool


class EligibilityOut(BaseModel):
    can_receive_orders: bool | None
    can_send_orders: bool | None
    reasons: list[str]


class SendabilityOut(BaseModel):
    ok: bool
    reasons: list[str]
