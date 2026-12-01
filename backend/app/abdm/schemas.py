"""Request/response models of the ABDM routes (verification; the operator's API in Task A8)."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints

from app.results.schemas import AbhaOut


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VerifyStartIn(_In):
    #: ABHA_NUMBER / ABHA_ADDRESS: the ABHA number or address the ORDER carries. Review C-7: a SENDER never names an
    #: identifier here (a code would go to whoever owns it) — it corrects the order (PATCH /orders/{order_id}/abha).
    method: Literal["ABHA_NUMBER", "ABHA_ADDRESS"]
    #: Review round 2 (Q-5): ONLY the patient's own route, and ONLY on an order sent with NO ABHA: their own ABHA number
    #: (method ABHA_NUMBER) or address (ABHA_ADDRESS). The code goes to the mobile registered with THAT ABHA, and its
    #: verified details must be the order's patient's before it binds the order.
    abha_number: Annotated[str, StringConstraints(max_length=20)] | None = None
    abha_address: Annotated[str, StringConstraints(max_length=64)] | None = None


class AbhaCorrectionIn(_In):
    """Review round 2 (Q-5): the sender sets or corrects the ABHA number and/or address on its own order."""
    abha_number: Annotated[str, StringConstraints(max_length=20)] | None = None
    abha_address: Annotated[str, StringConstraints(max_length=64)] | None = None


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
