"""Request/response models of the ABDM routes (verification; the operator's API in Task A8)."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints

from app.results.schemas import AbhaOut


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VerifyStartIn(_In):
    #: ABHA_NUMBER / ABHA_ADDRESS: the ABHA number or address the ORDER carries. Review C-7: an identifier is never
    #: taken from this request (a code would go to whoever owns it) — put it on the order first.
    method: Literal["ABHA_NUMBER", "ABHA_ADDRESS"]


class VerifyStartOut(BaseModel):
    attempt_id: uuid.UUID
    expires_in_seconds: int
    sent_to: str


class VerifyConfirmIn(_In):
    attempt_id: uuid.UUID
    otp: Annotated[str, StringConstraints(pattern=r"^[0-9]{6}$")]
    #: Optional: "Add the results of this order to your ABHA record?" answered with the verification — recorded as the
    #: ABHA HOLDER's own answer (channel ABHA_HOLDER_OTP; P6-15).
    agree: bool | None = None


class VerifyOut(BaseModel):
    verified: bool
    abha_mask: str | None
    abha_address_mask: str
    kyc_verified: bool | None
    abha: AbhaOut
