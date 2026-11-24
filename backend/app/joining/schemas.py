from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

from app.members.models import AppKind, Channel, MemberKind
from app.members.profile import (
    AbdmClientId,
    AddressIn,
    CeRegistration,
    DoctorCreate,
    HfrId,
    Location,
    NablNumber,
    OpeningHours,
    PersonName,
    WebhookUrl,
)
from app.members.schemas import LegalName
from app.people.models import UserRole
from app.people.schemas import Email, Phone
from app.security import contacts


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MemberInviteCreate(_In):
    """Operator invite and public sign-up: who to invite and where to send the link."""
    kind: MemberKind
    legal_name: LegalName
    channel: Channel
    destination: Annotated[str, Field(max_length=254)]

    @field_validator("destination")
    @classmethod
    def _fits_channel(cls, value: str, info: ValidationInfo) -> str:
        channel = info.data.get("channel")
        if channel is None:
            return value
        return contacts.normalise_phone(value) if channel.is_phone else contacts.normalise_email(value)


class NominationCreate(MemberInviteCreate):
    """A member nominates a lab or clinic (ruling P-13: no preference is created by nominating)."""
    kind: Literal[MemberKind.LAB, MemberKind.CLINIC]


class InviteIssued(BaseModel):
    member_id: uuid.UUID
    invite_id: uuid.UUID
    expires_at: datetime
    destination_mask: str


class InvitePeek(BaseModel):
    purpose: str
    member_kind: MemberKind
    legal_name: str
    destination_mask: str
    expires_at: datetime
    role: str | None


class AdminIn(_In):
    full_name: PersonName
    phone: Phone
    email: Email | None = None


class _JoinBase(_In):
    legal_name: LegalName
    address: AddressIn


class ClinicJoin(_JoinBase):
    kind: Literal["CLINIC"]
    hfr_id: HfrId | None = None
    doctors: Annotated[list[DoctorCreate], Field(min_length=1, max_length=50)]
    admin: AdminIn


class LabJoin(_JoinBase):
    kind: Literal["LAB"]
    hfr_id: HfrId | None = None
    ce_registration: CeRegistration
    location: Location
    opening_hours: OpeningHours
    nabl_number: NablNumber | None = None
    admin: AdminIn


class AppJoin(_In):
    kind: Literal["APP"]
    legal_name: LegalName
    address: AddressIn | None = None
    app_kind: AppKind
    webhook_url: WebhookUrl
    abdm_client_id: AbdmClientId | None = None


JoinSubmission = Annotated[ClinicJoin | LabJoin | AppJoin, Field(discriminator="kind")]


class StaffAccept(_In):
    accept: Literal[True]


class InviteCompleted(BaseModel):
    purpose: str
    member_id: uuid.UUID
    channel_confirmed: bool
    #: What to do next: sign in by phone OTP (CLINIC/LAB) or wait for the operator (APP: API only).
    next_step: Literal["SIGN_IN", "AWAIT_VERIFICATION"]


class StaffInviteCreate(_In):
    role: UserRole
    full_name: PersonName
    phone: Phone
    doctor_id: uuid.UUID | None = None


class StaffInviteIssued(BaseModel):
    invite_id: uuid.UUID
    role: str
    expires_at: datetime
    destination_mask: str


class PendingStaffInvite(BaseModel):
    id: uuid.UUID
    role: str
    invitee_name: str | None
    destination_mask: str
    expires_at: datetime
    created_at: datetime


class PendingStaffInvites(BaseModel):
    items: list[PendingStaffInvite]
