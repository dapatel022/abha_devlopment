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
from app.abdm.schemas import AbhaCorrectionIn, VerifyConfirmIn, VerifyOut, VerifyStartIn, VerifyStartOut
from app.auth.deps import MemberCaller, open_to_every_role, write_roles
from app.config import get_settings
from app.db import DbSession
from app.errors import ApiError
from app.idempotency import IdempotencyDep
from app.orders.router_patient import PatientDep
from app.results.schemas import AbhaOut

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
    supplied = _supplied(body)
    await db.commit()
    return await verification.start(patient.order_id, method=body.method,
                                    evidence=verification.evidence_for_patient(patient), supplied=supplied)


def _supplied(body: VerifyStartIn) -> str | None:
    """Review round 2 (Q-5): the patient's own ABHA, of the kind the method names."""
    own, other = ((body.abha_number, body.abha_address) if body.method == "ABHA_NUMBER"
                  else (body.abha_address, body.abha_number))
    if other is not None:
        raise ApiError(422, "ABHA_METHOD_MISMATCH", "Send the ABHA number with method ABHA_NUMBER, or the ABHA address "
                       "with method ABHA_ADDRESS", "method")
    return own


@router.post("/patient/order/abha/verify/confirm", response_model=VerifyOut)
@open_to_every_role
async def patient_verify_confirm(body: VerifyConfirmIn, patient: PatientDep, db: DbSession):
    _on()
    _result_session(patient)
    if body.ask_patient or body.question_version is not None:
        raise ApiError(422, "SENDER_FIELDS_ONLY", "ask_patient and question_version are for senders", "ask_patient")
    await db.commit()
    return await verification.confirm(patient.order_id, attempt_id=body.attempt_id, otp=body.otp, agree=body.agree,
                                      evidence=verification.evidence_for_patient(patient))


async def _sender_order(db, caller, order_id: uuid.UUID, body: VerifyConfirmIn | None = None) -> uuid.UUID:
    """Review C-8: a sender ACTION like cancel and resend-link — ``own_only`` (a doctor acts only on orders in their own
    name, even when the clinic lets doctors see all its orders) and the family-app actor rule, the same calls.
    Review round 3 (S-2): a clinic's or EHR's ABHA decision is refused HERE, before the code is used."""
    from app.orders import service as orders
    _on()
    order = await orders.visible_order(db, caller, order_id, own_only=True)
    orders.require_family_actor(caller, order, "verifies the ABHA")
    if body is not None and order.family_account_ref is None and (body.agree is not None
                                                                   or body.question_version is not None):
        raise ApiError(422, "ABHA_DECISION_PATIENT_ONLY", verification.PATIENT_ONLY, "agree")
    await db.commit()
    return order.id


@router.post("/orders/{order_id}/abha/verify/start", response_model=VerifyStartOut)
@write_roles("DOCTOR", "CLINIC_STAFF")
async def sender_verify_start(order_id: uuid.UUID, body: VerifyStartIn, caller: MemberCaller, db: DbSession):
    if body.abha_number is not None or body.abha_address is not None:
        # Review C-7 stays for senders: a code goes only to an ABHA the ORDER carries.
        raise ApiError(422, "ABHA_FROM_ORDER_ONLY", f"A sender never names an ABHA here: correct the order first with "
                       f"PATCH /api/v1/orders/{order_id}/abha, then ask for the code", "abha_number")
    oid = await _sender_order(db, caller, order_id)
    return await verification.start(oid, method=body.method, evidence=verification.evidence_for_member(caller))


@router.post("/orders/{order_id}/abha/verify/confirm", response_model=VerifyOut)
@write_roles("DOCTOR", "CLINIC_STAFF")
async def sender_verify_confirm(order_id: uuid.UUID, body: VerifyConfirmIn, caller: MemberCaller, db: DbSession):
    """The sender confirms the ABHA the ORDER carries with the code ABDM sent to that ABHA's own mobile — identity
    evidence only. Review round 3 (S-2): only the patient decides whether results go to their ABHA record — a clinic or
    its EHR that sends ``agree`` (true or false) gets 422 ``ABHA_DECISION_PATIENT_ONLY`` before the code is used; send
    ``ask_patient: true`` to text the patient their results link instead. A family app may send ``agree`` (the app's
    answer, counted only on the account holder's or a child's order) with ``question_version``. The answer's ``abha``
    for a clinic order carries ``patient_answered`` and ``abha_binding``, never the patient's answer."""
    oid = await _sender_order(db, caller, order_id, body)
    out = await verification.confirm(oid, attempt_id=body.attempt_id, otp=body.otp, agree=body.agree,
                                     evidence=verification.evidence_for_member(caller),
                                     question_version=body.question_version)
    if body.ask_patient:
        out.patient_asked = await _ask_patient(caller, oid)
    return out


async def _ask_patient(caller, order_id: uuid.UUID) -> bool:
    """Review round 3 (S-2): the sender asks that the patient be asked — a new RESULT link texted to the order's phone
    (the ABHA question is on that page), through the clinic's own resend-link rules (limits, audit). False when the
    order has no results yet, or a limit refuses it (the patient gets the link with the results anyway)."""
    from app.db import SessionLocal
    from app.orders import service as orders
    from app.orders.models import Order
    async with SessionLocal() as db, db.begin():
        order = await db.get(Order, order_id)
        await orders.lock_parties(db, order)
        order = await orders.lock_order(db, order_id)
        try:
            async with db.begin_nested():
                await orders.resend_link(db, caller, order, "RESULT")
        except ApiError:
            return False
    return True


@router.patch("/orders/{order_id}/abha", response_model=AbhaOut)
@write_roles("DOCTOR", "CLINIC_STAFF")
async def correct_abha(order_id: uuid.UUID, body: AbhaCorrectionIn, caller: MemberCaller, db: DbSession,
                       idem: IdempotencyDep):
    """Review round 2 (Q-5): the order's SENDER sets or corrects its ABHA number and/or address — refused 409
    ``ABHA_LOCKED`` once the order's results are linked (or being linked) to an ABHA record, or once ABDM's code bound
    the order to a different ABHA. ``Idempotency-Key`` required; a family app names the person (``X-Actor-Id``);
    audited. Works with ABDM off. The patient then confirms the ABHA with ABDM's code as usual."""
    from app.abdm import correction
    from app.orders import service as orders
    order = await orders.visible_order(db, caller, order_id, own_only=True)
    orders.require_family_actor(caller, order, "corrected the ABHA")
    if idem.key is None:
        raise ApiError(422, "IDEMPOTENCY_KEY_REQUIRED", "Send an Idempotency-Key header with every ABHA correction",
                       "Idempotency-Key")
    if (replay := await idem.begin(caller, body)) is not None:
        return replay
    out = await correction.correct(db, caller, order_id, body.abha_number, body.abha_address)
    return await idem.finish(200, out)
