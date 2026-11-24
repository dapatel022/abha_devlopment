from __future__ import annotations

import unicodedata
import uuid
from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints

from app.members.models import MemberKind, VerificationStatus

#: No control characters (NUL crashed the database driver with a 500; others corrupt logs and screens).
_PRINTABLE = r"^[^\x00-\x1f\x7f]*$"
_SPOOFING = {*range(0x80, 0xA0), *range(0x202A, 0x202F), *range(0x2066, 0x206A), 0x200E, 0x200F, 0x2028, 0x2029}


def _display_safe(value: str) -> str:
    """NFC-normalise; refuse C1 controls, bidi overrides/isolates/marks and line separators
    (they let one lab's name display as another's — a neutrality problem for the lab list).
    Zero-width joiner/non-joiner stay allowed: Indic scripts need them."""
    value = unicodedata.normalize("NFC", value)
    if any(ord(ch) in _SPOOFING for ch in value):
        raise ValueError("contains invisible or direction-changing characters")
    return value


LegalName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=255, pattern=_PRINTABLE),
                      AfterValidator(_display_safe)]
KeyName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=_PRINTABLE),
                    AfterValidator(_display_safe)]


class MemberCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: MemberKind
    legal_name: LegalName


class MemberOut(BaseModel):
    id: uuid.UUID
    kind: MemberKind
    legal_name: str
    verification_status: VerificationStatus
    suspended: bool
    channel_confirmed: bool
    created_at: datetime

    @classmethod
    def of(cls, member) -> MemberOut:
        return cls(id=member.id, kind=member.kind, legal_name=member.legal_name,
                   verification_status=member.verification_status, suspended=member.suspended_at is not None,
                   channel_confirmed=member.channel_confirmed_at is not None, created_at=member.created_at)


class MemberPage(BaseModel):
    items: list[MemberOut]
    next_after: str | None


class ApiKeyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: KeyName


class ApiKeyIssued(BaseModel):
    """The ONLY response that ever contains a raw key."""
    id: uuid.UUID
    key: str
    key_prefix: str
    created_at: datetime


class ApiKeyRevoked(BaseModel):
    id: uuid.UUID
    revoked_at: datetime
