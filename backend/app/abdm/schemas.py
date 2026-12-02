"""Request/response models of the ABDM routes (verification; the operator's API in Task A8)."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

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
    agree: bool | None = Field(None, description=(
        "The answer to \"Add the results of this order to your ABHA record?\" sent with the code. On the patient's "
        "own route it is the ABHA holder's answer; from a family app it is the app's answer (it counts only on the "
        "account holder's or a child's order). A clinic or its EHR never answers for the patient: any value from "
        "them is refused with 422 ABHA_DECISION_PATIENT_ONLY, before the code is used (review round 3, S-2)."))
    ask_patient: bool = Field(False, description=(
        "Senders only: after a successful check, text the patient a new results link (where the ABHA question is), "
        "when the order has results. ``patient_asked`` in the answer says whether a link was sent."))
    question_version: Literal["FAMILY_APP_UNSPECIFIED", "FAMILY_APP_ABHA_Q1"] | None = Field(None, description=(
        "Family apps only, with ``agree``: the wording the app showed (default FAMILY_APP_UNSPECIFIED)."))


class VerifyOut(BaseModel):
    verified: bool
    abha_mask: str | None
    abha_address_mask: str
    kyc_verified: bool | None
    abha: AbhaOut
    #: Review round 3 (S-2): a sender's ``ask_patient`` — True when a new results link was texted; None when not asked.
    patient_asked: bool | None = None
