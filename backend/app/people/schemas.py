from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints, model_validator

from app.security import contacts

Phone = Annotated[str, StringConstraints(max_length=32), AfterValidator(contacts.normalise_phone)]
Email = Annotated[str, StringConstraints(max_length=254), AfterValidator(contacts.normalise_email)]


class OtpRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    phone: Phone | None = None
    email: Email | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> OtpRequest:
        if (self.phone is None) == (self.email is None):
            raise ValueError("send exactly one of phone or email")
        return self


class OtpRequested(BaseModel):
    challenge_id: uuid.UUID
    expires_in_seconds: int


class OtpVerify(BaseModel):
    model_config = ConfigDict(extra="forbid")
    challenge_id: uuid.UUID
    code: Annotated[str, StringConstraints(pattern=r"^[0-9]{6}$")]


class UserOut(BaseModel):
    id: uuid.UUID
    full_name: str
    phone_mask: str


class MembershipOut(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID | None
    member_kind: str | None
    legal_name: str | None
    role: str


class SignedIn(BaseModel):
    session_token: str
    expires_at: datetime
    user: UserOut
    memberships: list[MembershipOut]
    #: Created for your phone by someone else; usable only after you accept each one.
    pending_memberships: list[MembershipOut]


class Me(BaseModel):
    user: UserOut
    memberships: list[MembershipOut]
    pending_memberships: list[MembershipOut]


class MemberPersonOut(BaseModel):
    """A member's view of one of its people: masks only."""
    id: uuid.UUID
    user_id: uuid.UUID
    full_name: str
    phone_mask: str
    role: str
    created_at: datetime


class MemberPeople(BaseModel):
    items: list[MemberPersonOut]


class EmailConfirmationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: Email


class EmailConfirm(OtpVerify):
    pass


class EmailConfirmed(BaseModel):
    email_mask: str
    confirmed: bool
