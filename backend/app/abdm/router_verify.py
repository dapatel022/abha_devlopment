"""ABHA verification routes (P6-14; Task A7). Every route answers 409 ``ABDM_OFF`` while ABDM is switched off.

- ``POST /api/v1/patient/order/abha/verify/start|confirm`` — the patient's RESULT-link session for the order (the same
  dependency as ``GET/POST /patient/order/abha``).
- ``POST /api/v1/orders/{order_id}/abha/verify/start|confirm`` — the order's sender: a clinic session or key, an EHR
  acting for the clinic, or a family app (``X-Actor-Id`` required). Same scope rules as reading the order.

The request's own transaction is committed BEFORE ABDM is called (DONT-DO #46): verification uses short sessions."""

from __future__ import annotations

import uuid

from fastapi import APIRouter

from app.abdm import verification
from app.abdm.schemas import VerifyConfirmIn, VerifyOut, VerifyStartIn, VerifyStartOut
from app.auth.deps import MemberCaller, open_to_every_role, write_roles
from app.config import get_settings
from app.db import DbSession
from app.errors import ApiError
from app.orders.router_patient import PatientDep

router = APIRouter(prefix="/api/v1", tags=["abha"])


def _on() -> None:
    if not get_settings().ABDM_ENABLED:
        raise ApiError(409, "ABDM_OFF", "ABHA verification is not available: ABDM is switched off", None)


def _result_session(patient) -> None:
    from app.results.router_patient import _result_session as check
    check(patient)


@router.post("/patient/order/abha/verify/start", response_model=VerifyStartOut)
@open_to_every_role
async def patient_verify_start(body: VerifyStartIn, patient: PatientDep, db: DbSession):
    """An OTP is sent by ABDM to the mobile number REGISTERED WITH THE ABHA (which may not be this phone)."""
    _on()
    _result_session(patient)
    await db.commit()
    return await verification.start(patient.order_id, method=body.method, abha_address=body.abha_address,
                                    evidence=verification.evidence_for_patient(patient))


@router.post("/patient/order/abha/verify/confirm", response_model=VerifyOut)
@open_to_every_role
async def patient_verify_confirm(body: VerifyConfirmIn, patient: PatientDep, db: DbSession):
    _on()
    _result_session(patient)
    await db.commit()
    return await verification.confirm(patient.order_id, attempt_id=body.attempt_id, otp=body.otp, agree=body.agree,
                                      evidence=verification.evidence_for_patient(patient))


async def _sender_order(db, caller, order_id: uuid.UUID) -> uuid.UUID:
    """Review C-8: a sender ACTION like cancel and resend-link — ``own_only`` (a doctor acts only on orders in their own
    name, even when the clinic lets doctors see all its orders) and the family-app actor rule, the same calls."""
    from app.orders import service as orders
    _on()
    order = await orders.visible_order(db, caller, order_id, own_only=True)
    orders.require_family_actor(caller, order, "verifies the ABHA")
    await db.commit()
    return order.id


@router.post("/orders/{order_id}/abha/verify/start", response_model=VerifyStartOut)
@write_roles("DOCTOR", "CLINIC_STAFF")
async def sender_verify_start(order_id: uuid.UUID, body: VerifyStartIn, caller: MemberCaller, db: DbSession):
    oid = await _sender_order(db, caller, order_id)
    return await verification.start(oid, method=body.method, abha_address=body.abha_address,
                                    evidence=verification.evidence_for_member(caller))


@router.post("/orders/{order_id}/abha/verify/confirm", response_model=VerifyOut)
@write_roles("DOCTOR", "CLINIC_STAFF")
async def sender_verify_confirm(order_id: uuid.UUID, body: VerifyConfirmIn, caller: MemberCaller, db: DbSession):
    oid = await _sender_order(db, caller, order_id)
    return await verification.confirm(oid, attempt_id=body.attempt_id, otp=body.otp, agree=body.agree,
                                      evidence=verification.evidence_for_member(caller))
