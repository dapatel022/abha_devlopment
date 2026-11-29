"""ABHA verification through M1 (P6-7, P6-14, P6-15; research §2.3) — tested against the FAKE gateway only.

★ An OTP goes to the mobile REGISTERED WITH THE ABHA (not the order's phone): a successful verification is IDENTITY
  evidence (which ABHA). Review round 1 (P-3): ``agree`` sent with it is recorded as the answer of WHOEVER sent it —
  the patient's own route (their result link): the ABHA holder (ABHA_HOLDER_OTP); a clinic, or its EHR, on a clinic
  order: CLINIC (counts there under the per-order rule, owner Q1); a family app: FAMILY_APP (never counts for an adult
  relative). A sender can never record the holder's own act.
★ NEVER RETRIED, NEVER STORED (P6-7): the OTP calls run inline in the person's request, once; a failure goes straight
  back. Their ledger rows carry no body. The OTP and the login tokens live in memory for one request only; only ABDM's
  ``txnId`` is kept (encrypted) between "send me a code" and "here is the code".
★ At most ``ABHA_VERIFY_OTP_PER_ORDER_PER_DAY`` codes per order per India day (429 TOO_MANY_ABHA_CODES): protects the
  patient from ABDM's 24-hour block (ABDM-1027). A wrong code uses its attempt up (ledger Ruling A7-1).
★ No transaction is open while ABDM is called (DONT-DO #46): short sessions before and after.
★ EVERY identifier the order carries must equal the verified profile's (409 ABHA_DIFFERS, nothing stored).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal

from sqlalchemy import func, select, text, update

from app.abdm import backoff
from app.abdm.abha_ids import format_abha_number, normalise_abha_address, protect_abha_address
from app.abdm.client import send_sync
from app.abdm.models import AbhaVerification, AbhaVerificationAttempt, VerificationMethod
from app.abdm.operations import Op
from app.abdm.rsa_oaep import CertificateCache, encrypt_oaep_sha1
from app.abdm.schemas import VerifyOut, VerifyStartOut
from app.config import get_settings
from app.db import SessionLocal
from app.errors import ApiError
from app.security import contacts, crypto

SENT_TO = "the mobile number registered with this ABHA"


@dataclass
class VerifyEvidence:
    patient_session_id: uuid.UUID | None = None
    api_key_id: uuid.UUID | None = None
    declared_actor: str | None = None
    member_session_id: uuid.UUID | None = None
    #: Review C-7: the SENDER member when a sender asked (None: the patient, through the order's link).
    sender_member_id: uuid.UUID | None = None
    #: The audit row's actor (who acted), never stored on the verification.
    audit: dict | None = None


async def _fetch_certificate(kind: str) -> str:
    result = await send_sync(Op.ABHA_CERT if kind == "abha" else Op.PHR_CERT, None)
    key = (result.json or {}).get("publicKey") if isinstance(result.json, dict) else None
    if result.error is not None or not key:
        raise _abdm_failed(result)
    return key


_certs: CertificateCache | None = None


def reset_cache() -> None:
    global _certs
    _certs = None


def _cache() -> CertificateCache:
    global _certs
    if _certs is None:
        _certs = CertificateCache(_fetch_certificate, ttl_seconds=get_settings().ABDM_CERT_CACHE_SECONDS)
    return _certs


def _abdm_failed(result) -> ApiError:
    if result.error is not None and result.error.code == "ABDM_PAUSED":
        return ApiError(503, "ABDM_PAUSED", "ABDM is not taking requests right now; please try again later", None)
    code = result.error.code if result.error is not None else None
    return ApiError(502, "ABDM_ERROR", "ABDM could not complete this step; please try again", code)


def _digits(value: str | None) -> str | None:
    return "".join(ch for ch in value if ch.isdigit()) if value else None


async def latest_verification(db, order_id: uuid.UUID) -> AbhaVerification | None:
    return (await db.execute(select(AbhaVerification).where(AbhaVerification.order_id == order_id)
                             .order_by(AbhaVerification.seq.desc()).limit(1))).scalar_one_or_none()


async def start(order_id: uuid.UUID, *, method: Literal["ABHA_NUMBER", "ABHA_ADDRESS"],
                evidence: VerifyEvidence) -> VerifyStartOut:
    """Review C-7 (revised): a code goes ONLY to the ABHA number or address the ORDER carries (never one from the
    request). Budgets a day (India date): per order and initiator (the patient's link / the senders); per (sender, ABHA);
    and, for SENDERS only, ABHA_VERIFY_SENDER_OTP_PER_ABHA_PER_DAY per ABHA across all senders. The patient's own route
    is never refused because senders used their budgets; it has its own: per ABHA across all orders and per (order phone,
    ABHA), so a new order never resets them. An ABHA that ABDM does not know gets the SAME answer as one it
    knows (no code is sent; the confirm then answers "not accepted")."""
    from app.orders.models import Order
    s = get_settings()
    sender = evidence.sender_member_id
    route = VerificationMethod.M1_ABHA_NUMBER_OTP if method == "ABHA_NUMBER" else VerificationMethod.M1_ABHA_ADDRESS_OTP
    async with SessionLocal() as db, db.begin():
        order = await db.get(Order, order_id)
        number = crypto.decrypt(order.abha_encrypted) if order.abha_encrypted else None
        address = crypto.decrypt(order.abha_address_encrypted) if order.abha_address_encrypted else None
        if route == VerificationMethod.M1_ABHA_NUMBER_OTP and number is None:
            raise ApiError(409, "ABHA_NOT_ON_ORDER", "This order carries no ABHA number; ask the clinic or app that "
                           "placed the order to add it, or confirm the ABHA address instead if the order has one",
                           "method")
        if route == VerificationMethod.M1_ABHA_ADDRESS_OTP and address is None:
            raise ApiError(409, "ABHA_NOT_ON_ORDER", "This order carries no ABHA address; ask the clinic or app that "
                           "placed the order to add it, or confirm the ABHA number instead if the order has one",
                           "method")
        if route == VerificationMethod.M1_ABHA_NUMBER_OTP:
            address = None
        # Review round 1 (security minor M-8 / data M-3): the number and the address identify ONE person — one budget.
        # An earlier attempt is "the same ABHA" when its order carries this number or this address, or it named this
        # address.
        nd = crypto.lookup_digests(_digits(number), purpose="abha") if number else []
        order_address = crypto.decrypt(order.abha_address_encrypted) if order.abha_address_encrypted else None
        ad = crypto.lookup_digests(order_address, purpose="abha_address") if order_address else []
        same_abha = ("(EXISTS (SELECT 1 FROM orders o WHERE o.id = a.order_id AND (o.abha_digest = ANY(:nd) OR "
                     "o.abha_address_digest = ANY(:ad))) OR a.abha_address_digest = ANY(:ad))")
        digests = {"nd": nd, "ad": ad}
        identifiers = [crypto.lookup_digest(_digits(number), purpose="abha")] if number else []
        identifiers += [crypto.lookup_digest(order_address, purpose="abha_address")] if order_address else []
        # Serialised per order AND per identifier (both, sorted), counted BEFORE anything is sent (DONT-DO #38).
        for key in sorted({f"abha-verify:{order_id}", *(f"abha-verify:{i}" for i in identifiers)}):
            await db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": key})
        today = "(a.created_at AT TIME ZONE 'Asia/Kolkata')::date = (now() AT TIME ZONE 'Asia/Kolkata')::date"
        by = "a.initiated_by = 'SENDER'" if sender is not None else "a.initiated_by = 'PATIENT'"
        counts = [(await db.execute(text(f"SELECT count(*) FROM abha_verification_attempts a WHERE a.order_id = :o "
                                         f"AND {by} AND {today}"), {"o": order_id})).scalar_one()]
        limits = [s.ABHA_VERIFY_OTP_PER_ORDER_PER_DAY]
        if sender is not None:
            counts.append((await db.execute(text(
                f"SELECT count(*) FROM abha_verification_attempts a WHERE a.sender_member_id = :m AND {same_abha} "
                f"AND {today}"), {"m": sender, **digests})).scalar_one())
            limits.append(s.ABHA_VERIFY_OTP_PER_ORDER_PER_DAY)
            counts.append((await db.execute(text(
                f"SELECT count(*) FROM abha_verification_attempts a WHERE a.initiated_by = 'SENDER' AND {same_abha} "
                f"AND {today}"), digests)).scalar_one())
            limits.append(s.ABHA_VERIFY_SENDER_OTP_PER_ABHA_PER_DAY)
        else:
            counts.append((await db.execute(text(
                f"SELECT count(*) FROM abha_verification_attempts a WHERE a.initiated_by = 'PATIENT' AND {same_abha} "
                f"AND {today}"), digests)).scalar_one())
            limits.append(s.ABHA_VERIFY_PATIENT_OTP_PER_ABHA_PER_DAY)
            counts.append((await db.execute(text(
                f"SELECT count(*) FROM abha_verification_attempts a JOIN orders po ON po.id = a.order_id WHERE "
                f"a.initiated_by = 'PATIENT' AND po.phone_digest = :p AND {same_abha} AND {today}"),
                {**digests, "p": order.phone_digest})).scalar_one())
            limits.append(s.ABHA_VERIFY_PATIENT_OTP_PER_PHONE_PER_ABHA_PER_DAY)
        if any(n >= limit for n, limit in zip(counts, limits, strict=True)):
            raise ApiError(429, "TOO_MANY_ABHA_CODES", "Too many ABHA codes were requested today; please try again "
                           "tomorrow", None)
        if await backoff.paused_until(db, "abha") is not None:
            raise ApiError(503, "ABDM_PAUSED", "ABDM is not taking requests right now; please try again later", None)
        hf, ef = contacts.current_fingerprints()
        attempt = AbhaVerificationAttempt(order_id=order_id, method=route,
                                          initiated_by="SENDER" if sender is not None else "PATIENT",
                                          sender_member_id=sender,
                                          expires_at=func.now() + timedelta(minutes=s.ABHA_VERIFY_ATTEMPT_MINUTES))
        if address is not None:
            p = protect_abha_address(address)
            attempt.abha_address_digest, attempt.abha_address_encrypted = p.digest, p.encrypted
            attempt.hmac_key_fp, attempt.enc_key_fp = hf, ef
        db.add(attempt)
        await db.flush()
        attempt_id = attempt.id
    started = VerifyStartOut(attempt_id=attempt_id, expires_in_seconds=s.ABHA_VERIFY_ATTEMPT_MINUTES * 60,
                             sent_to=SENT_TO)
    # ---- ABDM, once, no transaction open
    if route == VerificationMethod.M1_ABHA_NUMBER_OTP:
        key = await _cache().get("abha")
        result = await send_sync(Op.ABHA_LOGIN_OTP, {
            "scope": ["abha-login", "mobile-verify"], "loginHint": "abha-number",
            "loginId": encrypt_oaep_sha1(format_abha_number(number), key), "otpSystem": "abdm"}, order_id=order_id)
    else:
        result = await send_sync(Op.PHR_SEARCH, {"abhaAddress": address}, order_id=order_id)
        if result.error is None:
            key = await _cache().get("phr")
            result = await send_sync(Op.PHR_LOGIN_OTP, {
                "scope": ["abha-address-login", "mobile-verify"], "loginHint": "abha-address",
                "loginId": encrypt_oaep_sha1(address, key), "otpSystem": "abdm"}, order_id=order_id)
    txn = (result.json or {}).get("txnId") if isinstance(result.json, dict) else None
    if result.error is not None and 400 <= result.status < 500 and result.error.code != "ABDM_PAUSED":
        return started          # not found (or refused): the SAME answer; no code was sent; confirm says "not accepted"
    if result.error is not None or not isinstance(txn, str) or not txn:
        await _close(attempt_id, "OTP_FAILED")
        raise _abdm_failed(result)
    async with SessionLocal() as db, db.begin():
        hf, ef = contacts.current_fingerprints()
        await db.execute(update(AbhaVerificationAttempt).where(AbhaVerificationAttempt.id == attempt_id).values(
            txn_encrypted=crypto.encrypt(txn), otp_requested_at=func.now(), hmac_key_fp=hf, enc_key_fp=ef))
    return started


async def _close(attempt_id: uuid.UUID, reason: str) -> None:
    async with SessionLocal() as db, db.begin():
        await db.execute(update(AbhaVerificationAttempt).where(
            AbhaVerificationAttempt.id == attempt_id, AbhaVerificationAttempt.closed_at.is_(None)).values(
            closed_at=func.now(), close_reason=reason, txn_encrypted=None))


async def confirm(order_id: uuid.UUID, *, attempt_id: uuid.UUID, otp: str, agree: bool | None,
                  evidence: VerifyEvidence) -> VerifyOut:
    from app.orders import service as orders
    from app.orders.models import Order
    from app.results import abha as results_abha
    async with SessionLocal() as db, db.begin():
        # Review C-6: CLAIM the attempt atomically before anything reaches ABDM (DONT-DO #61): a second, concurrent
        # submission finds it claimed and gets 410.
        claimed = (await db.execute(
            update(AbhaVerificationAttempt).where(
                AbhaVerificationAttempt.id == attempt_id, AbhaVerificationAttempt.order_id == order_id,
                AbhaVerificationAttempt.closed_at.is_(None), AbhaVerificationAttempt.otp_submitted_at.is_(None))
            .values(otp_submitted_at=func.now())
            .returning(AbhaVerificationAttempt.method, AbhaVerificationAttempt.txn_encrypted,
                       AbhaVerificationAttempt.abha_address_encrypted,
                       (AbhaVerificationAttempt.expires_at <= func.now()).label("expired")))).first()
        if claimed is None:
            exists = (await db.execute(select(AbhaVerificationAttempt.id).where(
                AbhaVerificationAttempt.id == attempt_id, AbhaVerificationAttempt.order_id == order_id))).first()
            if exists is None:
                raise ApiError(404, "ATTEMPT_NOT_FOUND", "No such verification attempt for this order", "attempt_id")
            raise ApiError(410, "ABHA_ATTEMPT_USED", "This code was already used or failed; ask for a new code",
                           "attempt_id")
        method, txn_encrypted, address_encrypted, expired = claimed
        txn = crypto.decrypt(txn_encrypted) if txn_encrypted else None
        attempt_address = crypto.decrypt(address_encrypted) if address_encrypted else None
        order = await db.get(Order, order_id)
        order_number = _digits(crypto.decrypt(order.abha_encrypted)) if order.abha_encrypted else None
        order_address = crypto.decrypt(order.abha_address_encrypted) if order.abha_address_encrypted else None
    if expired:
        await _close(attempt_id, "EXPIRED")
        raise ApiError(410, "ABHA_ATTEMPT_EXPIRED", "This code has expired; ask for a new one", "attempt_id")
    if txn is None:
        await _close(attempt_id, "OTP_WRONG")       # no code was sent (an ABHA ABDM does not know): the same answer
        raise _otp_wrong()
    # ---- ABDM: verify the code (once), then the profile
    if method == VerificationMethod.M1_ABHA_NUMBER_OTP:
        key = await _cache().get("abha")
        login = await send_sync(Op.ABHA_LOGIN_VERIFY, {
            "scope": ["abha-login", "mobile-verify"],
            "authData": {"authMethods": ["otp"], "otp": {"txnId": txn, "otpValue": encrypt_oaep_sha1(otp, key)}}},
            order_id=order_id)
        if login.error is not None:
            await _close(attempt_id, "OTP_WRONG" if login.status // 100 == 4 else "FAILED")
            if login.status // 100 == 4 and login.error.code != "ABDM_PAUSED":
                raise _otp_wrong()
            raise _abdm_failed(login)
        data = login.json if isinstance(login.json, dict) else {}
        t_token = data.get("token")
        account = next((a for a in data.get("accounts") or [] if isinstance(a, dict)
                        and _digits(str(a.get("ABHANumber", ""))) == order_number), None)
        if account is None or not t_token:
            await _close(attempt_id, "DIFFERS")
            raise _differs()
        user = await send_sync(Op.ABHA_VERIFY_USER, {"ABHANumber": account["ABHANumber"], "txnId": txn},
                               t_token=t_token, order_id=order_id)
        x_token = (user.json or {}).get("token") if isinstance(user.json, dict) else None
        if user.error is not None or not x_token:
            await _close(attempt_id, "FAILED")
            raise _abdm_failed(user)
        profile_result = await send_sync(Op.ABHA_PROFILE, None, x_token=x_token, order_id=order_id)
        profile = profile_result.json if isinstance(profile_result.json, dict) else None
        if profile_result.error is not None or profile is None:
            await _close(attempt_id, "FAILED")
            raise _abdm_failed(profile_result)
    else:
        key = await _cache().get("phr")
        login = await send_sync(Op.PHR_LOGIN_VERIFY, {
            "scope": ["abha-address-login", "mobile-verify"],
            "authData": {"authMethods": ["otp"], "otp": {"txnId": txn, "otpValue": encrypt_oaep_sha1(otp, key)}}},
            order_id=order_id)
        if login.error is not None:
            await _close(attempt_id, "OTP_WRONG" if login.status // 100 == 4 else "FAILED")
            if login.status // 100 == 4 and login.error.code != "ABDM_PAUSED":
                raise _otp_wrong()
            raise _abdm_failed(login)
        profile = (login.json or {}).get("profile") if isinstance(login.json, dict) else None
        if not isinstance(profile, dict):
            await _close(attempt_id, "FAILED")
            raise _abdm_failed(login)
    # ---- compare every identifier the order carries (P6-14)
    profile_number = _digits(str(profile.get("ABHANumber") or "")) or None
    try:
        profile_address = normalise_abha_address(str(profile.get("preferredAbhaAddress")
                                                     or profile.get("abhaAddress") or ""))
    except ValueError:
        await _close(attempt_id, "DIFFERS")
        raise _differs() from None
    if (order_number is not None and order_number != profile_number) or (
            order_address is not None and order_address != profile_address) or (
            attempt_address is not None and attempt_address != profile_address):
        await _close(attempt_id, "DIFFERS")
        raise _differs()
    kyc = profile.get("kycVerified") if isinstance(profile.get("kycVerified"), bool) else None
    # ---- record, under the order lock (lock_parties first — the global lock order)
    async with SessionLocal() as db, db.begin():
        order = await db.get(Order, order_id)
        await orders.lock_parties(db, order)
        order = await orders.lock_order(db, order_id)
        hf, ef = contacts.current_fingerprints()
        address = protect_abha_address(profile_address)
        number = profile_number or order_number
        v = AbhaVerification(
            order_id=order_id, method=method, abha_address_digest=address.digest,
            abha_address_encrypted=address.encrypted, abha_address_mask=address.mask, kyc_verified=kyc,
            patient_session_id=evidence.patient_session_id, member_session_id=evidence.member_session_id,
            api_key_id=evidence.api_key_id if evidence.member_session_id is None else None,
            declared_actor=evidence.declared_actor if evidence.api_key_id and evidence.member_session_id is None
            else None, hmac_key_fp=hf, enc_key_fp=ef)
        if number:
            v.abha_digest = crypto.lookup_digest(number, purpose="abha")
            v.abha_encrypted = crypto.encrypt(number)
            v.abha_mask = crypto.mask_abha(number)
        db.add(v)
        await db.flush()
        audit = evidence.audit or {}
        from app.audit.service import AuditService
        await AuditService(db).record(**audit, action="abha.verified", subject_type="order", subject_id=str(order_id),
                                      detail={"order_id": order_id, "method": method.value, "kyc_verified": kyc})
        await db.execute(update(AbhaVerificationAttempt).where(AbhaVerificationAttempt.id == attempt_id).values(
            closed_at=func.now(), close_reason="VERIFIED", txn_encrypted=None))
        if agree is not None:
            await _record_answer(db, order, agree, verification_id=v.id, evidence=evidence, audit=audit)
        from app.abdm.publish import requeue_waiting
        await requeue_waiting(db, order_id=order_id)
        view = await results_abha.view(db, order)
        return VerifyOut(verified=True, abha_mask=v.abha_mask, abha_address_mask=v.abha_address_mask,
                         kyc_verified=kyc, abha=view)


def _otp_wrong() -> ApiError:
    """Never ABDM's own code in the answer (review C-7): a wrong code and an ABHA ABDM does not know look the same."""
    return ApiError(422, "ABHA_OTP_WRONG", "The code was not accepted; ask for a new code", "otp")


def _differs() -> ApiError:
    return ApiError(409, "ABHA_DIFFERS", "The ABHA you verified is not the one given with this order; nothing was "
                    "changed. Check that you used the ABHA on the order, or ask the clinic or app that placed the "
                    "order to correct it", None)


async def _record_answer(db, order, agree: bool, *, verification_id, evidence: VerifyEvidence, audit: dict) -> None:
    """Review round 1 (P-3): the answer is the SENDER's — never the ABHA holder's unless the patient's own route sent
    it. The verification stays identity evidence either way."""
    from app.errors import ApiError as _ApiError
    from app.orders.service import adult_relative
    from app.results import abha as results_abha
    if evidence.patient_session_id is not None:
        await results_abha.record_by_holder(db, order, agree, verification_id=verification_id, audit=audit)
    elif order.clinic_member_id is not None:
        await results_abha.record_by_clinic(db, order, agree, verification_id=verification_id, audit=audit)
    else:
        try:
            async with db.begin_nested():
                await results_abha.record_for_app(db, order, agree, api_key_id=evidence.api_key_id,
                                                  declared_actor=evidence.declared_actor, audit=audit,
                                                  deny_if_holder_decided=adult_relative(order))
        except _ApiError as refused:
            if refused.code != "PHONE_HOLDER_DECIDED":
                raise              # the holder answered through the order's link: the app's answer is not recorded


def evidence_for_patient(patient: Any) -> VerifyEvidence:
    return VerifyEvidence(patient_session_id=patient.session_id, audit={
        "actor_key_id": None, "actor_type": "LINK", "actor_user_id": f"patient_link:{patient.link_id}",
        "member_id": None})


def evidence_for_member(caller: Any) -> VerifyEvidence:
    return VerifyEvidence(api_key_id=caller.key_id, declared_actor=caller.actor_user_id,
                          member_session_id=caller.session_id, sender_member_id=caller.member_id, audit={
                              "actor_key_id": caller.key_id, "actor_type": caller.actor_type,
                              "actor_user_id": caller.actor_user_id, "member_id": caller.member_id})
