"""Publishing a report to the patient's ABHA record (P6-11..P6-15, P6-25, P6-26, P6-30, P6-31; Task A9).

★ DATABASE WORK ONLY: ``on_publish_requested`` (the body of the ``abha.publish_requested`` outbox handler when ABDM is
  on) writes ledger rows in its own transaction; the ABDM loop sends them. An ABDM outage never delays the outbox.
★ THE GATE (P6-13), here AND again at sending (``PRE_SEND_GATES``) with the order locked: the policy allows the order's
  LATEST answer (adult relative: only the ABHA holder's own act), the report is current, the lab is ready (approved HFR
  id, bridge, DPA), the ABHA is verified, the quiet period has passed.
★ ONE care context per (order, lab); opaque references; a bland display (P6-11).
★ A publication is recorded only when ABDM CONFIRMS (``linking``), once per report chain (the root id), never through
  billing (K-6, K-9).
"""

from __future__ import annotations

import base64
import secrets
import uuid

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.abdm import policy
from app.abdm.models import (
    AbdmCareContext,
    AbdmCareContextEvent,
    AbdmLinkToken,
    AbdmPatientRef,
    AbdmRequest,
    AbdmRequestStatus,
    CareContextEventKind,
    CareContextState,
    LabAbdmProfile,
)
from app.abdm.operations import Op
from app.config import get_settings
from app.security import contacts, crypto

IN_FLIGHT = (AbdmRequestStatus.QUEUED, AbdmRequestStatus.SENDING, AbdmRequestStatus.ACCEPTED)
GENDER = {"FEMALE": "F", "MALE": "M", "OTHER": "O"}


def opaque_reference() -> str:
    return "RHX" + base64.b32encode(secrets.token_bytes(10)).decode()[:10]


async def root_of(db: AsyncSession, report_id: uuid.UUID) -> uuid.UUID:
    from app.results.models import OrderReport
    current = report_id
    while True:
        parent = (await db.execute(select(OrderReport.corrects_report_id).where(OrderReport.id == current))
                  ).scalar_one()
        if parent is None:
            return current
        current = parent


async def current_roots(db: AsyncSession, order_id: uuid.UUID, lab_id: uuid.UUID) -> dict[uuid.UUID, uuid.UUID]:
    """{root report id: current report id} for the order's CURRENT reports at that lab."""
    from app.results.models import OrderReport
    out = {}
    for rid in (await db.execute(select(OrderReport.id).where(
            OrderReport.order_id == order_id, OrderReport.lab_member_id == lab_id, OrderReport.superseded_at.is_(None),
            OrderReport.withdrawn_at.is_(None)).order_by(OrderReport.version))).scalars():
        out[await root_of(db, rid)] = rid
    return out


async def _in_flight(db: AsyncSession, op: Op, care_context_id: uuid.UUID) -> bool:
    return (await db.execute(select(AbdmRequest.id).where(
        AbdmRequest.op == op, AbdmRequest.care_context_id == care_context_id,
        AbdmRequest.status.in_(IN_FLIGHT)).limit(1))).first() is not None


async def valid_token(db: AsyncSession, lab_id: uuid.UUID, address_digests: list[str]) -> AbdmLinkToken | None:
    """P6-17: the newest token of (lab, ABHA address) with more than a day left."""
    return (await db.execute(select(AbdmLinkToken).where(
        AbdmLinkToken.lab_member_id == lab_id, AbdmLinkToken.abha_address_digest.in_(address_digests),
        AbdmLinkToken.expires_at > func.now() + text("interval '1 day'"))
        .order_by(AbdmLinkToken.obtained_at.desc()).limit(1))).scalar_one_or_none()


async def _gate_state(db: AsyncSession, order) -> tuple:
    """(decision row, allows_link, sms_allowed, lab ready, lab, profile, verification) for a LOCKED order."""
    from app.members.models import Member
    from app.orders.service import adult_relative
    row = await policy.effective_answer(db, order)          # Q-R3-SR1: the answer that still counts
    decision = row.decision if row else None
    g = await policy.order_gate(db, order, gate="link")      # the ONE gate (C-9, C-11): binding = M1 only
    lab = await db.get(Member, order.lab_member_id) if order.lab_member_id else None
    profile = await db.get(LabAbdmProfile, lab.id) if lab is not None else None
    sms = policy.sms_allowed_for(decision, row.channel if row else None, counting=policy.counting_for(order),
                                 adult_relative=adult_relative(order))
    return row, g.agreed, sms, g.lab_ready, lab, profile, g.binding


async def _locked(db: AsyncSession, order_id: uuid.UUID):
    from app.orders import service as orders
    from app.orders.models import Order
    order = await db.get(Order, order_id)
    await orders.lock_parties(db, order)
    return await orders.lock_order(db, order_id)


async def _quiet_left(db: AsyncSession, report_id: uuid.UUID) -> float:
    minutes = int(get_settings().ABDM_LINK_QUIET_MINUTES)
    if minutes <= 0:
        return 0.0
    return float((await db.execute(text(
        "SELECT greatest(0, extract(epoch FROM (created_at + make_interval(mins => :m) - now()))) FROM order_reports "
        "WHERE id = :r"), {"m": minutes, "r": report_id})).scalar_one())


async def on_publish_requested(db: AsyncSession, order_id: uuid.UUID, report_id: uuid.UUID) -> None:
    from app.abdm.ledger import queue_call
    from app.outbox.service import enqueue
    from app.results.abha import report_still_current
    from app.results.models import OrderReport
    order = await _locked(db, order_id)
    report = await db.get(OrderReport, report_id)
    if report is None or not await report_still_current(db, report_id) or report.lab_member_id != order.lab_member_id:
        return
    _row, allowed, sms, ready, lab, profile, verification = await _gate_state(db, order)
    if not ready:
        return                         # WAITING_FOR_LAB: readiness re-queues (P6-30)
    if not allowed and not sms:
        return
    left = await _quiet_left(db, report_id)
    if left > 0:                       # OD6-4: a mistake caught quickly never reaches ABHA
        await enqueue(db, event_type="abha.publish_requested", payload={"order_id": order_id, "report_id": report_id},
                      member_id=order.lab_member_id, delay_seconds=left + 1)
        return
    if verification is None:
        # Review round 2 (Q-3, Q-15): ABDM texts the patient only when their ABHA app could then FIND the order.
        from app.abdm.discovery import could_be_discovered
        if sms and could_be_discovered(order) and not (await db.execute(select(AbdmRequest.id).where(
                AbdmRequest.op == Op.SMS_NOTIFY, AbdmRequest.order_id == order_id).limit(1))).first():
            from app.abdm import shapes
            await queue_call(db, Op.SMS_NOTIFY, shapes.sms_notify(
                phone=crypto.decrypt(order.phone_encrypted), hip_id=lab.hfr_id, hip_name=profile.hip_name),
                facility_id=lab.hfr_id, order_id=order_id)
        return                         # WAITING_FOR_ABHA_CHECK
    if not allowed:
        return
    cc = await ensure_care_context(db, order, lab, profile, verification)
    address = crypto.decrypt(verification.abha_address_encrypted)
    token = await valid_token(db, lab.id, crypto.lookup_digests(address, purpose="abha_address"))
    if token is None:
        if not await _in_flight(db, Op.GENERATE_LINK_TOKEN, cc.id):
            from app.abdm import shapes
            from app.abdm.abha_ids import format_abha_number
            await queue_call(db, Op.GENERATE_LINK_TOKEN, shapes.generate_link_token(
                abha_address=address, name=order.patient_name, gender=GENDER.get(order.patient_sex.value, "O"),
                year_of_birth=order.patient_birth_date.year if order.patient_birth_date else None,
                abha_number=format_abha_number(crypto.decrypt(verification.abha_encrypted))
                if verification.abha_encrypted else None),
                facility_id=lab.hfr_id, order_id=order_id, care_context_id=cc.id)
        return
    if cc.state != CareContextState.LINKED:
        if not await _in_flight(db, Op.LINK_CARE_CONTEXT, cc.id):
            await queue_link(db, order, cc, lab, token, address)
        return
    # LINKED: a new chain or a new version (a correction) is announced (design §4.2b: the replacement).
    root = await root_of(db, report_id)
    published = (await db.execute(text("SELECT 1 FROM abha_publications WHERE root_report_id = :r"),
                                  {"r": root})).first() is not None
    # Data M-4 (Ruling A9-7): a version RESTORED by withdrawing its correction is current again since that withdrawal —
    # announced again; the dedupe counts from the moment it became current.
    restored_at = (await db.execute(text("SELECT max(withdrawn_at) FROM order_reports WHERE corrects_report_id = :r"),
                                    {"r": report_id})).scalar_one()
    if published and root == report_id and restored_at is None:
        return
    since = max(report.created_at, restored_at) if restored_at is not None else report.created_at
    if (await db.execute(select(AbdmRequest.id).where(
            AbdmRequest.op == Op.CONTEXT_NOTIFY, AbdmRequest.care_context_id == cc.id,
            AbdmRequest.root_report_id == root, AbdmRequest.created_at >= since).limit(1))).first():
        return
    if await serving_stopped(db, cc.id):
        return
    from app.abdm import shapes
    await queue_call(db, Op.CONTEXT_NOTIFY, shapes.context_notify(
        abha_address=address, reference=cc.reference, created=report.created_at, hip_id=lab.hfr_id),
        facility_id=lab.hfr_id, order_id=order_id, care_context_id=cc.id, root_report_id=root)


async def queue_link(db: AsyncSession, order, cc: AbdmCareContext, lab, token: AbdmLinkToken, address: str) -> None:
    from app.abdm.ledger import queue_call
    ref = await db.get(AbdmPatientRef, cc.patient_ref_id)
    from app.abdm import shapes
    row = await queue_call(db, Op.LINK_CARE_CONTEXT, shapes.link_care_context(
        abha_address=address, patient_reference=ref.reference, patient_display=order.patient_name,
        reference=cc.reference, display=cc.display),
        facility_id=lab.hfr_id, order_id=order.id, care_context_id=cc.id, link_token_id=token.id)
    for root in await current_roots(db, order.id, lab.id):
        db.add(AbdmCareContextEvent(care_context_id=cc.id, kind=CareContextEventKind.LINK_REQUESTED,
                                    root_report_id=root, request_id=row.id))
    if cc.state != CareContextState.LINKING:
        cc.state = CareContextState.LINKING
    await db.flush()


async def ensure_care_context(db: AsyncSession, order, lab, profile, verification) -> AbdmCareContext:
    from sqlalchemy.dialects.postgresql import insert

    from app.abdm.policy import care_context_display
    from app.results.models import OrderReport
    digest, encrypted = verification.abha_address_digest, verification.abha_address_encrypted
    address = crypto.decrypt(encrypted)
    digests = crypto.lookup_digests(address, purpose="abha_address")
    ref = (await db.execute(select(AbdmPatientRef).where(
        AbdmPatientRef.lab_member_id == lab.id, AbdmPatientRef.abha_address_digest.in_(digests)))).scalar_one_or_none()
    hf, ef = contacts.current_fingerprints()
    if ref is None:
        await db.execute(insert(AbdmPatientRef).values(
            lab_member_id=lab.id, abha_address_digest=crypto.lookup_digest(address, purpose="abha_address"),
            abha_address_encrypted=crypto.encrypt(address), hmac_key_fp=hf, enc_key_fp=ef,
            reference=opaque_reference()).on_conflict_do_nothing())
        ref = (await db.execute(select(AbdmPatientRef).where(
            AbdmPatientRef.lab_member_id == lab.id, AbdmPatientRef.abha_address_digest.in_(digests)))).scalar_one()
    cc = (await db.execute(select(AbdmCareContext).where(
        AbdmCareContext.order_id == order.id, AbdmCareContext.lab_member_id == lab.id,
        AbdmCareContext.state != CareContextState.WRONG_PATIENT))).scalar_one_or_none()
    if cc is None:
        first = (await db.execute(select(func.min(OrderReport.created_at)).where(
            OrderReport.order_id == order.id, OrderReport.lab_member_id == lab.id))).scalar_one()
        cc = AbdmCareContext(order_id=order.id, lab_member_id=lab.id, reference=opaque_reference(),
                             display=care_context_display(profile.hip_name, first), patient_ref_id=ref.id,
                             abha_address_digest=crypto.lookup_digest(address, purpose="abha_address"),
                             abha_address_encrypted=crypto.encrypt(address), hmac_key_fp=hf, enc_key_fp=ef,
                             state=CareContextState.PENDING_TOKEN)
        db.add(cc)
        await db.flush()
    elif cc.abha_address_digest is None:
        cc.abha_address_digest = crypto.lookup_digest(address, purpose="abha_address")
        cc.abha_address_encrypted = crypto.encrypt(address)
        cc.hmac_key_fp, cc.enc_key_fp = hf, ef
        if cc.patient_ref_id is None:
            cc.patient_ref_id = ref.id
        await db.flush()
    del digest
    return cc


async def serving_stopped(db: AsyncSession, care_context_id: uuid.UUID) -> bool:
    """A "no" after linking stops serving and notifying (OD6-7) — the shared gate (policy.order_allowed, C-9)."""
    from app.orders.models import Order
    cc = await db.get(AbdmCareContext, care_context_id)
    address = crypto.decrypt(cc.abha_address_encrypted) if cc.abha_address_encrypted else None
    if address is None:
        return True
    return not await policy.order_allowed(db, await db.get(Order, cc.order_id), gate="link", address=address)


async def serving_reason(db: AsyncSession, cc: AbdmCareContext):
    """Review round 1 (P-9, P-18): may this LINKED care context's records be served now — None, or the honest reason
    why not. The gate's AGREEMENT and BINDING questions (C-11), and whether the lab is still SERVED; never its
    readiness for new linking (a suspended lab, a missing DPA or one missed bridge check never cut a patient off, Q-1).
    DECLINED only when the patient's latest answer IS a "no"; NOT_AGREED when the agreement no longer counts otherwise."""
    from app.abdm.models import HiItemReason
    from app.abdm.readiness import lab_served
    from app.orders.models import Order
    from app.orders.service import adult_relative
    from app.results.models import AbhaDecision
    order = await db.get(Order, cc.order_id)
    row = await policy.effective_answer(db, order)          # Q-R3-SR1: the answer that still counts
    decision = row.decision if row else None
    if decision == AbhaDecision.DECLINED:
        return HiItemReason.DECLINED
    if not policy.order_allows(decision, row.channel if row else None, counting=policy.counting_for(order),
                               adult_relative=adult_relative(order), gate="link"):
        return HiItemReason.NOT_AGREED
    address = crypto.decrypt(cc.abha_address_encrypted) if cc.abha_address_encrypted else None
    binding = await policy.m1_binding(db, order.id)
    if address is None or binding is None or binding.abha_address_digest not in crypto.lookup_digests(
            address, purpose="abha_address"):
        return HiItemReason.NOT_OURS
    if not await lab_served(db, cc.lab_member_id):
        return HiItemReason.LAB_NOT_SERVED
    return None


# ------------------------------------------------------------------------------------ the gate again, at sending
async def _gate(db: AsyncSession, req: AbdmRequest, *, sms: bool = False) -> bool:
    if req.order_id is None:
        return False
    order = await _locked(db, req.order_id)
    if req.care_context_id is not None:
        # Review round 3 (S-1): a row queued for a care context later marked wrong-patient is never sent.
        cc = await db.get(AbdmCareContext, req.care_context_id)
        if cc is None or cc.state == CareContextState.WRONG_PATIENT:
            return False
    _row, allowed, sms_ok, ready, lab, _profile, verification = await _gate_state(db, order)
    if not ready or lab is None or lab.hfr_id != req.facility_id:
        return False
    if sms:
        from app.abdm.discovery import could_be_discovered
        return sms_ok and verification is None and could_be_discovered(order)
    if not allowed or verification is None:
        return False
    roots = await current_roots(db, order.id, lab.id)
    if not roots:
        return False                   # withdrawn (or superseded by nothing): never linked
    if req.root_report_id is not None and req.root_report_id not in roots:
        return False
    # Review round 1 (data P01, P-4): the quiet period is re-checked AT SENDING — a link waits for every current report,
    # a notify for its own chain's; the publish is queued again for after the quiet period, so nothing is lost.
    checked = roots.values() if req.op == Op.LINK_CARE_CONTEXT else (
        [roots[req.root_report_id]] if req.op == Op.CONTEXT_NOTIFY and req.root_report_id in roots else [])
    for rid in checked:
        left = await _quiet_left(db, rid)
        if left > 0:
            from app.outbox.service import enqueue
            await enqueue(db, event_type="abha.publish_requested", payload={"order_id": order.id, "report_id": rid},
                          member_id=order.lab_member_id, delay_seconds=left + 1)
            return False
    return True


async def gate_link(db: AsyncSession, req: AbdmRequest) -> bool:
    return await _gate(db, req)


async def gate_sms(db: AsyncSession, req: AbdmRequest) -> bool:
    return await _gate(db, req, sms=True)


def register_gates() -> None:
    from app.abdm import dispatcher
    dispatcher.PRE_SEND_GATES.update({Op.GENERATE_LINK_TOKEN: gate_link, Op.LINK_CARE_CONTEXT: gate_link,
                                      Op.CONTEXT_NOTIFY: gate_link, Op.SMS_NOTIFY: gate_sms})


register_gates()


# ------------------------------------------------------------------------------------ re-queueing (P6-30)
async def requeue_waiting(db: AsyncSession, *, lab_id: uuid.UUID | None = None,
                          order_id: uuid.UUID | None = None) -> int:
    """Queue ``abha.publish_requested`` for every CURRENT report of the orders (at their current lab) whose latest
    answer the policy allows — or lets the SMS link go. Idempotent: the gate and the unique publication row stop
    duplicates."""
    from app.orders.models import Order
    from app.outbox.service import enqueue
    from app.results.models import AbhaAgreement, OrderReport
    latest = (select(AbhaAgreement.decision).where(AbhaAgreement.order_id == Order.id)
              .order_by(AbhaAgreement.seq.desc()).limit(1).correlate(Order).scalar_subquery())
    q = (select(OrderReport.id, OrderReport.order_id, OrderReport.lab_member_id, latest.label("decision"))
         .join(Order, Order.id == OrderReport.order_id)
         .where(OrderReport.superseded_at.is_(None), OrderReport.withdrawn_at.is_(None),
                OrderReport.lab_member_id == Order.lab_member_id))
    if lab_id is not None:
        q = q.where(OrderReport.lab_member_id == lab_id)
    if order_id is not None:
        q = q.where(OrderReport.order_id == order_id)
    n = 0
    for rid, oid, lid, decision in (await db.execute(q.order_by(OrderReport.created_at))).all():
        if policy.may_queue(decision) or policy.sms_allowed(decision):
            await enqueue(db, event_type="abha.publish_requested", payload={"order_id": oid, "report_id": rid},
                          member_id=lid)
            n += 1
    return n


# ------------------------------------------------------------------------------------ what the patient sees (P6-31)
MESSAGES = {
    #: Review round 1 (P-6): an adult relative whose ABHA is confirmed, when only the family app said yes.
    "WAITING_FOR_YOUR_ANSWER": "The family member who ordered this test asked for its results to be added to your ABHA "
                               "record. Only you can decide: please answer the question above.",
    #: Review round 1 (spec M-3): the only report that was added was withdrawn by the lab.
    #: Review round 2 (spec M-2): never a promise the network cannot keep (a wrong-patient withdrawal usually has no
    #: replacement).
    "WITHDRAWN_BY_LAB": "The lab withdrew the results that were added to your ABHA record; they are no longer sent to "
                        "anyone through ABHA. Your ABHA app may still list them. If the lab sends a new report, it will "
                        "be added after the usual waiting time, as long as your answer is still yes.",
    "WAITING_FOR_ABHA_CHECK": "Thank you. Before the results of this order are added, please confirm your ABHA: ABDM "
                              "will send a code to the mobile number registered with your ABHA.",
    "WAITING_FOR_LAB": "Thank you. This lab is not yet connected to ABHA. The results of this order will be added when "
                       "it is. Nothing has been sent yet.",
    "ADDING": "The results of this order are being added to your ABHA record.",
    "ADDED": "The results of this order were added to your ABHA record. Later corrections will be added too.",
    #: Review round 1 (spec M-2, OD6-7 wording — the owner confirms it).
    "STOPPED_AFTER_ADDING": "We will not send the results of this order to anyone through ABHA unless you answer yes "
                            "again. Results already added stay in any ABHA app that has already fetched them, and your "
                            "ABHA app may keep listing them: ABDM gives us no way to remove them.",
}


async def publish_view(db: AsyncSession, order) -> tuple[str, str] | None:
    """(status, message) while ABDM is on, or None to keep the plan-04B texts (WAITING_FOR_ABDM / NOT_REQUESTED)."""
    from app.results.models import AbhaDecision
    row, allowed, _sms, ready, lab, _profile, verification = await _gate_state(db, order)
    decision = row.decision if row else None
    linked = lab is not None and (await db.execute(select(AbdmCareContext.id).where(
        AbdmCareContext.order_id == order.id, AbdmCareContext.lab_member_id == lab.id,
        AbdmCareContext.state == CareContextState.LINKED))).first() is not None
    if not allowed:
        if linked:
            return "STOPPED_AFTER_ADDING", MESSAGES["STOPPED_AFTER_ADDING"]
        if decision == AbhaDecision.AGREED and row.channel == "FAMILY_APP":
            # Adult relative, the app's yes only (P-6; review round 2, spec M-1): from the start — before and after the
            # ABHA check — the person is told the family member asked and that only they decide; never "Thank you".
            return "WAITING_FOR_YOUR_ANSWER", MESSAGES["WAITING_FOR_YOUR_ANSWER"]
        return None
    if linked:
        if not await current_roots(db, order.id, lab.id):
            return "WITHDRAWN_BY_LAB", MESSAGES["WITHDRAWN_BY_LAB"]
        return "ADDED", MESSAGES["ADDED"]
    if not ready:
        return "WAITING_FOR_LAB", MESSAGES["WAITING_FOR_LAB"]
    if verification is None:
        return "WAITING_FOR_ABHA_CHECK", MESSAGES["WAITING_FOR_ABHA_CHECK"]
    return "ADDING", MESSAGES["ADDING"]
