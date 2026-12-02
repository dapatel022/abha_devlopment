"""ABHA verification through M1 (P6-7, P6-14, P6-15; research §2.3) — tested against the FAKE gateway only.

★ An OTP goes to the mobile REGISTERED WITH THE ABHA (not the order's phone): a successful verification is IDENTITY
  evidence (which ABHA). ``agree`` sent with it is recorded as the answer of WHOEVER sent it — the patient's own route
  (their result link): the ABHA holder (ABHA_HOLDER_OTP); a family app: FAMILY_APP (counts only on a SELF or child
  order). Review round 2 (Q-1, reverses round 1's P-3): a clinic's or EHR's "agree" is the clinic's STATEMENT only —
  an audit row, never an agreement row; only the patient's own act is the patient's agreement (design §8.2 [LAW]).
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

from app.abdm import backoff, shapes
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


def _unavailable() -> ApiError:
    """Review round 3 (data M-3): the ABHA host is paused (it hung, throttled us or keeps saying our clock is off) —
    the person is answered at once, truthfully, and nothing is sent."""
    return ApiError(503, "ABHA_SERVICE_UNAVAILABLE", "The ABHA service is not answering right now; please try again "
                    "in a few minutes", None)


def _abdm_failed(result) -> ApiError:
    if result.error is not None and result.error.code == "ABDM_PAUSED":
        return _unavailable()
    code = result.error.code if result.error is not None else None
    return ApiError(502, "ABDM_ERROR", "ABDM could not complete this step; please try again", code)


def _digits(value: str | None) -> str | None:
    return "".join(ch for ch in value if ch.isdigit()) if value else None


async def latest_verification(db, order_id: uuid.UUID) -> AbhaVerification | None:
    return (await db.execute(select(AbhaVerification).where(AbhaVerification.order_id == order_id)
                             .order_by(AbhaVerification.seq.desc()).limit(1))).scalar_one_or_none()


def _not_on_order(order, route, *, sender: bool) -> ApiError:
    """Review round 2 (spec I-5 / M-4): every text names a step that exists — the sender is told the route; the patient
    to confirm their own ABHA on the page (an order sent with no ABHA) or to ask the clinic or app."""
    kind, other = (("number", "address") if route == VerificationMethod.M1_ABHA_NUMBER_OTP else ("address", "number"))
    has_other = (order.abha_address_encrypted if kind == "number" else order.abha_encrypted) is not None
    if sender:
        message = (f"This order carries no ABHA {kind}; add it with PATCH /api/v1/orders/{order.id}/abha"
                   + (f", or confirm the ABHA {other} the order carries instead" if has_other else ""))
    elif has_other:
        message = (f"This order carries no ABHA {kind}; confirm the ABHA {other} it carries instead, or ask the clinic "
                   f"or app that placed the order to add the {kind}")
    else:
        message = ("No ABHA was given with this order: confirm your own ABHA on this page (send your ABHA number or "
                   "address with this request), or ask the clinic or app that placed the order to add it")
    return ApiError(409, "ABHA_NOT_ON_ORDER", message, "method")


async def start(order_id: uuid.UUID, *, method: Literal["ABHA_NUMBER", "ABHA_ADDRESS"],
                evidence: VerifyEvidence, supplied: str | None = None) -> VerifyStartOut:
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
        supplied_digest = None
        if supplied is not None:
            # Review round 2 (Q-5): the patient's OWN ABHA, only on an order sent with no ABHA and not yet bound — never
            # to replace an ABHA the sender put on the order (the sender corrects that; DONT-DO #31, #103).
            from app.abdm.policy import m1_binding
            if number is not None or address is not None or await m1_binding(db, order_id) is not None:
                raise ApiError(409, "ABHA_ON_ORDER", await _on_order_text(db, order_id), "abha_number")
            from app.orders.service import _protect_abha, _protect_abha_address
            if route == VerificationMethod.M1_ABHA_NUMBER_OTP:
                number = crypto.decrypt(_protect_abha(supplied)[1])
                supplied_digest = crypto.lookup_digest(number, purpose="abha")
            else:
                address = crypto.decrypt(_protect_abha_address(supplied)[1])
        if route == VerificationMethod.M1_ABHA_NUMBER_OTP and number is None:
            raise _not_on_order(order, route, sender=sender is not None)
        if route == VerificationMethod.M1_ABHA_ADDRESS_OTP and address is None:
            raise _not_on_order(order, route, sender=sender is not None)
        if route == VerificationMethod.M1_ABHA_NUMBER_OTP:
            address = None
        # Review round 1 (security minor M-8 / data M-3): the number and the address identify ONE person — one budget.
        # An earlier attempt is "the same ABHA" when its order carries this number or this address, or it named this
        # address.
        nd = crypto.lookup_digests(_digits(number), purpose="abha") if number else []
        order_address = crypto.decrypt(order.abha_address_encrypted) if order.abha_address_encrypted else (
            address if supplied is not None else None)
        ad = crypto.lookup_digests(order_address, purpose="abha_address") if order_address else []
        # Review round 2 (Q-5): an attempt that NAMED this ABHA (the patient's own, on an order sent without one)
        # counts for it too — by its number or its address.
        same_abha = ("(EXISTS (SELECT 1 FROM orders o WHERE o.id = a.order_id AND (o.abha_digest = ANY(:nd) OR "
                     "o.abha_address_digest = ANY(:ad))) OR a.abha_address_digest = ANY(:ad) OR "
                     "a.abha_digest = ANY(:nd))")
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
            raise _unavailable()
        hf, ef = contacts.current_fingerprints()
        attempt = AbhaVerificationAttempt(order_id=order_id, method=route,
                                          initiated_by="SENDER" if sender is not None else "PATIENT",
                                          sender_member_id=sender,
                                          expires_at=func.now() + timedelta(minutes=s.ABHA_VERIFY_ATTEMPT_MINUTES))
        if address is not None:
            p = protect_abha_address(address)
            attempt.abha_address_digest, attempt.abha_address_encrypted = p.digest, p.encrypted
            attempt.hmac_key_fp, attempt.enc_key_fp = hf, ef
        if supplied_digest is not None:
            # Review round 3 (data M-2): the ciphertext beside the keyed digest, so a key rotation re-keys the digest.
            attempt.abha_digest, attempt.abha_encrypted = supplied_digest, crypto.encrypt(number)
            attempt.hmac_key_fp, attempt.enc_key_fp = hf, ef
        db.add(attempt)
        await db.flush()
        attempt_id = attempt.id
    started = VerifyStartOut(attempt_id=attempt_id, expires_in_seconds=s.ABHA_VERIFY_ATTEMPT_MINUTES * 60,
                             sent_to=SENT_TO)
    # ---- ABDM, once, no transaction open
    if route == VerificationMethod.M1_ABHA_NUMBER_OTP:
        key = await _cache().get("abha")
        result = await send_sync(Op.ABHA_LOGIN_OTP, shapes.abha_login_otp(
            encrypted_number=encrypt_oaep_sha1(format_abha_number(number), key)), order_id=order_id)
    else:
        result = await send_sync(Op.PHR_SEARCH, shapes.phr_search(abha_address=address), order_id=order_id)
        if result.error is None:
            key = await _cache().get("phr")
            result = await send_sync(Op.PHR_LOGIN_OTP, shapes.phr_login_otp(
                encrypted_address=encrypt_oaep_sha1(address, key)), order_id=order_id)
    txn = (result.json or {}).get("txnId") if isinstance(result.json, dict) else None
    if (result.error is not None and 400 <= result.status < 500 and result.status != 401
            and result.error.code != "ABDM_PAUSED"):
        return started          # not found (or refused): the SAME answer; no code was sent; confirm says "not accepted"
    # Review round 3 (live check): a 401 is OUR session, never the ABHA — "try again" (the session is renewed).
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
                  evidence: VerifyEvidence, question_version: str | None = None) -> VerifyOut:
    from app.orders import service as orders
    from app.orders.models import Order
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
                       (AbhaVerificationAttempt.expires_at <= func.now()).label("expired"),
                       AbhaVerificationAttempt.abha_digest))).first()
        if claimed is None:
            exists = (await db.execute(select(AbhaVerificationAttempt.id).where(
                AbhaVerificationAttempt.id == attempt_id, AbhaVerificationAttempt.order_id == order_id))).first()
            if exists is None:
                raise ApiError(404, "ATTEMPT_NOT_FOUND", "No such verification attempt for this order", "attempt_id")
            raise ApiError(410, "ABHA_ATTEMPT_USED", "This code was already used or failed; ask for a new code",
                           "attempt_id")
        method, txn_encrypted, address_encrypted, expired, attempt_number_digest = claimed
        txn = crypto.decrypt(txn_encrypted) if txn_encrypted else None
        attempt_address = crypto.decrypt(address_encrypted) if address_encrypted else None
        order = await db.get(Order, order_id)
        order_number = _digits(crypto.decrypt(order.abha_encrypted)) if order.abha_encrypted else None
        order_address = crypto.decrypt(order.abha_address_encrypted) if order.abha_address_encrypted else None
        # Review round 2 (Q-5): the patient named their OWN ABHA on an order sent without one — its verified details
        # must then be the order's patient's. Review round 3 (S-1): so must EVERY binding's (``_person_differs``).
        self_named = order_number is None and order_address is None
        facts = _facts(order)
        seen = (order.abha_digest, order.abha_address_digest)       # security M-1: re-read under the lock
    if expired:
        await _close(attempt_id, "EXPIRED")
        raise ApiError(410, "ABHA_ATTEMPT_EXPIRED", "This code has expired; ask for a new one", "attempt_id")
    if txn is None:
        await _close(attempt_id, "OTP_WRONG")       # no code was sent (an ABHA ABDM does not know): the same answer
        raise _otp_wrong()
    # ---- ABDM: verify the code (once), then the profile
    if method == VerificationMethod.M1_ABHA_NUMBER_OTP:
        key = await _cache().get("abha")
        login = await send_sync(Op.ABHA_LOGIN_VERIFY, shapes.abha_login_verify(
            txn=txn, encrypted_otp=encrypt_oaep_sha1(otp, key)), order_id=order_id)
        if login.error is not None:
            await _close(attempt_id, "OTP_WRONG" if login.status // 100 == 4 else "FAILED")
            if login.status // 100 == 4 and login.error.code != "ABDM_PAUSED":
                raise _otp_wrong()
            raise _abdm_failed(login)
        data = login.json if isinstance(login.json, dict) else {}
        t_token = data.get("token")
        account = next((a for a in data.get("accounts") or [] if isinstance(a, dict) and _wanted(
            _digits(str(a.get("ABHANumber", ""))), order_number, attempt_number_digest)), None)
        if account is None or not t_token:
            await _close(attempt_id, "DIFFERS")
            raise _differs(sender=evidence.sender_member_id is not None)
        user = await send_sync(Op.ABHA_VERIFY_USER, shapes.abha_verify_user(abha_number=account["ABHANumber"], txn=txn),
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
        login = await send_sync(Op.PHR_LOGIN_VERIFY, shapes.phr_login_verify(
            txn=txn, encrypted_otp=encrypt_oaep_sha1(otp, key)), order_id=order_id)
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
        raise _differs(sender=evidence.sender_member_id is not None) from None
    sender = evidence.sender_member_id is not None
    if (order_number is not None and order_number != profile_number) or (
            order_address is not None and order_address != profile_address) or (
            attempt_address is not None and attempt_address != profile_address) or (
            attempt_number_digest is not None and not _wanted(profile_number, None, attempt_number_digest)):
        await _close(attempt_id, "DIFFERS")
        raise _differs(sender=sender)
    kyc = profile.get("kycVerified") if isinstance(profile.get("kycVerified"), bool) else None
    if self_named and method != VerificationMethod.M1_ABHA_NUMBER_OTP and kyc is not True:
        # Review round 3 (T-1, security I-1): a patient naming their OWN ABHA binds only a KYC-backed one — anyone can
        # make an ABHA address with typed-in details and a mobile OTP.
        await _close(attempt_id, "NEEDS_KYC")
        raise ApiError(409, "ABHA_SELF_LINK_NEEDS_KYC", SELF_LINK_NEEDS_KYC, None)
    # Review round 3 (S-1, spec I-1, security I-2; DONT-DO #31): ABDM's verified details are the ORDER's patient's —
    # whoever typed the ABHA (the clinic, the app, the patient). The relaxed name rule only when ABDM verified the
    # order's own ABHA number.
    if _person_differs(profile, facts, number_matches=order_number is not None and order_number == profile_number):
        await _close(attempt_id, "PERSON")
        raise _person_mismatch(order_id, sender=sender, self_named=self_named)
    if self_named and facts.birth_date is None and not _mobile_is_the_orders(profile, facts.phone_digest):
        await _close(attempt_id, "DIFFERS")
        raise ApiError(409, "ABHA_SELF_LINK_NEEDS_DOB", SELF_LINK_NEEDS_DOB, None)
    # ---- record, under the order lock (lock_parties first — the global lock order)
    async with SessionLocal() as db, db.begin():
        order = await db.get(Order, order_id)
        await orders.lock_parties(db, order)
        order = await orders.lock_order(db, order_id)
        from app.abdm.policy import m1_binding
        changed = (order.abha_digest, order.abha_address_digest) != seen or (
            self_named and await m1_binding(db, order_id) is not None)
        if not changed:
            return await _record(db, order, attempt_id=attempt_id, method=method, profile_address=profile_address,
                                 number=profile_number or order_number, kyc=kyc, agree=agree, evidence=evidence,
                                 question_version=question_version)
    # Security M-1: the order's ABHA changed (or another check bound it) while ABDM was being asked — nothing is bound
    # to what was checked; the attempt is closed.
    await _close(attempt_id, "CHANGED")
    raise ApiError(409, "ABHA_CHANGED", "The ABHA on this order changed while it was being checked; nothing was bound. "
                   "Ask for a new code and confirm the ABHA the order now carries.", None)


async def _record(db, order, *, attempt_id, method, profile_address, number, kyc, agree,
                  evidence: VerifyEvidence, question_version: str | None = None) -> VerifyOut:
    """Security M-1: called under the order lock after the order's ABHA was re-read unchanged."""
    from app.results import abha as results_abha
    order_id = order.id
    hf, ef = contacts.current_fingerprints()
    address = protect_abha_address(profile_address)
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
        await _record_answer(db, order, agree, verification_id=v.id, evidence=evidence, audit=audit,
                             question_version=question_version)
    from app.abdm.publish import requeue_waiting
    await requeue_waiting(db, order_id=order_id)
    view = await results_abha.view(db, order, for_patient=evidence.patient_session_id is not None)
    return VerifyOut(verified=True, abha_mask=v.abha_mask, abha_address_mask=v.abha_address_mask,
                     kyc_verified=kyc, abha=view)


def _otp_wrong() -> ApiError:
    """Never ABDM's own code in the answer (review C-7): a wrong code and an ABHA ABDM does not know look the same."""
    return ApiError(422, "ABHA_OTP_WRONG", "The code was not accepted; ask for a new code", "otp")


def _differs(*, sender: bool = False) -> ApiError:
    """Review round 2 (spec I-5 / M-4): the sender is told the route that corrects the order; the patient whom to ask.
    Nothing was bound, so the sender's correction works (review round 3, S-3)."""
    if sender:
        return ApiError(409, "ABHA_DIFFERS", "The ABHA verified is not the one on this order; nothing was changed. "
                        "If the order's ABHA is wrong, correct it with PATCH /api/v1/orders/{order_id}/abha", None)
    return ApiError(409, "ABHA_DIFFERS", "The ABHA you verified is not the one for this order; nothing was changed. "
                    "Check that you used the right ABHA, or ask the clinic or app that placed the order to correct the "
                    "ABHA on the order and then confirm it here", None)


#: Review round 3 (S-3, T-1): the patient's texts when they name their OWN ABHA — each names a step that exists.
SELF_LINK_NEEDS_DOB = ("This order has no date of birth, so the network cannot check that this ABHA is the patient's own. "
                       "Ask the clinic or app that placed the order to add your ABHA number or address to this order; "
                       "then confirm it here.")
SELF_LINK_NEEDS_KYC = ("This ABHA cannot be added by naming it here: only an ABHA whose details ABDM has checked against "
                       "an ID can. Confirm your ABHA number instead (send it with method ABHA_NUMBER), or ask the clinic "
                       "or app that placed the order to add your ABHA number or address to this order; then confirm it "
                       "here.")

#: Review round 3 (S-3): every ABHA error code raised in the ABDM and ABHA-answer code, with the routes its text names
#: (method, path) — a static test checks each route exists. An empty list: the text names no route (try again / a new
#: code on the same route).
_PATCH = ("PATCH", "/api/v1/orders/{order_id}/abha")
_PATIENT_START = ("POST", "/api/v1/patient/order/abha/verify/start")
_PATIENT_CONFIRM = ("POST", "/api/v1/patient/order/abha/verify/confirm")
_SENDER_START = ("POST", "/api/v1/orders/{order_id}/abha/verify/start")
_WRONG_ABHA = ("POST", "/api/v1/admin/abdm/orders/{order_id}/wrong-abha")
NEXT_STEPS: dict[str, list[tuple[str, str]]] = {
    "ABHA_NOT_ON_ORDER": [_PATCH, _PATIENT_START],
    "ABHA_ON_ORDER": [_PATCH, _PATIENT_START, _WRONG_ABHA],
    "ABHA_DIFFERS": [_PATCH, _PATIENT_START],
    "ABHA_PERSON_MISMATCH": [_PATCH, _PATIENT_START],
    "ABHA_SELF_LINK_NEEDS_DOB": [_PATCH, _PATIENT_START],
    "ABHA_SELF_LINK_NEEDS_KYC": [_PATCH, _PATIENT_START],
    "ABHA_CHANGED": [_PATIENT_START, _SENDER_START],
    "ABHA_OTP_WRONG": [_PATIENT_START, _SENDER_START],
    "ABHA_ATTEMPT_USED": [_PATIENT_START, _SENDER_START],
    "ABHA_ATTEMPT_EXPIRED": [_PATIENT_START, _SENDER_START],
    "ABHA_SERVICE_UNAVAILABLE": [],
    "ABHA_REQUIRED": [_PATCH],
    "ABHA_LOCKED": [_WRONG_ABHA],
    "ABHA_FROM_ORDER_ONLY": [_PATCH, _SENDER_START],
    "ABHA_METHOD_MISMATCH": [_PATIENT_START],
    "ABHA_DECISION_PATIENT_ONLY": [("POST", "/api/v1/patient/order/abha"), _PATIENT_CONFIRM],
    "ABHA_NOT_POSSIBLE": [_PATIENT_START, _PATCH],
}


def support_contact() -> str:
    """The network's support contact for a text (plan 07's settings), or the operator named plainly."""
    s = get_settings()
    contact = " or ".join(c for c in (s.NETWORK_SUPPORT_PHONE, s.NETWORK_SUPPORT_EMAIL) if c)
    return f"the network operator's support ({contact})" if contact else "the network operator's support"


async def _on_order_text(db, order_id) -> str:
    """Review round 3 (S-3): ABHA_ON_ORDER names the step that exists in THIS state — before linking the clinic or app
    can correct the order's ABHA (PATCH, which also replaces an unlinked binding, S-1); once linked only the network
    operator can mark a wrong ABHA (the wrong-ABHA route)."""
    linked = (await db.execute(text("SELECT EXISTS (SELECT 1 FROM abdm_care_contexts WHERE order_id = :o AND state IN "
                                    "('LINKED', 'LINKING'))"), {"o": order_id})).scalar_one()
    if linked:
        return ("The results of this order are already in an ABHA record. If that ABHA is not yours, contact "
                f"{support_contact()}: the network operator can stop the results being shared from it, and the right "
                "ABHA can then be added.")
    return ("This order already has an ABHA: confirm that one here, or ask the clinic or app that placed the order to "
            "correct the ABHA on the order, then confirm the corrected one here")


def _person_mismatch(order_id, *, sender: bool, self_named: bool) -> ApiError:
    """Review round 3 (S-1, S-3): nothing was bound, so the order's ABHA can still be corrected by its sender."""
    if sender:
        return ApiError(409, "ABHA_PERSON_MISMATCH", "ABDM's details for this ABHA (name, gender or year of birth) are not "
                        "those of the person this order is for; nothing was bound. If the order's ABHA is wrong, correct "
                        f"it with PATCH /api/v1/orders/{order_id}/abha", None)
    step = ("ask the clinic or app that placed the order to add your ABHA number or address to the order" if self_named
            else "ask the clinic or app that placed the order to correct the ABHA on the order")
    return ApiError(409, "ABHA_PERSON_MISMATCH", "ABDM's details for this ABHA (name, gender or year of birth) are not "
                    f"those of the person this order is for; nothing was bound. If this order needs another ABHA, {step}, "
                    "then confirm it here", None)


def _wanted(number: str | None, order_number: str | None, attempt_digest: str | None) -> bool:
    """The ABHA number this attempt is for: the order's, or (Q-5) the one the patient named (kept as a digest)."""
    if not number:
        return False
    if attempt_digest is not None:
        return attempt_digest in crypto.lookup_digests(number, purpose="abha")
    return number == order_number


@dataclass(frozen=True)
class PatientFacts:
    name: str
    sex: str
    birth_date: Any
    age_years: int | None
    #: The India year the age was recorded in (the year the age implies is this minus the age).
    age_year: int | None
    phone_digest: str


def _facts(order) -> PatientFacts:
    from datetime import timezone as _tz
    at = order.patient_age_recorded_at or order.created_at
    year = (at.astimezone(_tz(timedelta(hours=5, minutes=30))).year if at is not None else None)
    return PatientFacts(order.patient_name, order.patient_sex.value, order.patient_birth_date,
                        order.patient_age_years, year, order.phone_digest)


def _profile_name(profile: dict) -> str:
    return " ".join(str(profile.get(k) or "") for k in ("firstName", "middleName", "lastName")).strip() or str(
        profile.get("name") or "")


def _person_differs(profile: dict, facts: PatientFacts, *, number_matches: bool) -> bool:
    """Review round 3 (S-1): ABDM's verified profile is NOT the order's patient — the name (Q-3's relaxed rule only
    when ABDM verified the order's own ABHA number; else the strict rule, Q-19), the gender (not compared when the order
    says OTHER), the year of birth (equal to the birth date's year; with only an age, within ONE year of the year the
    age implies — missing or unreadable: differs)."""
    from app.abdm.discovery import names_match
    if not names_match(facts.name, _profile_name(profile), number_matches=number_matches):
        return True
    if facts.sex != "OTHER" and str(profile.get("gender") or "").upper()[:1] != facts.sex[:1]:
        return True
    try:
        year = int(str(profile.get("yearOfBirth") or "").strip())
    except ValueError:
        return True
    if facts.birth_date is not None:
        return year != facts.birth_date.year
    if facts.age_years is None or facts.age_year is None:
        return True
    return abs(year - (facts.age_year - facts.age_years)) > 1


def _mobile_is_the_orders(profile: dict, phone_digest: str) -> bool:
    """Review round 2 (Q-19, kept by round 3): a SELF-NAMED ABHA on an order with no birth date binds only when ABDM's
    verified mobile is the order's phone (digests compared)."""
    try:
        mobile = contacts.normalise_phone(str(profile.get("mobile") or ""))
    except ValueError:
        return False
    return phone_digest in contacts.phone_digests(mobile)


async def _record_answer(db, order, agree: bool, *, verification_id, evidence: VerifyEvidence, audit: dict,
                         question_version: str | None = None) -> None:
    """Review round 1 (P-3), round 2 (Q-1) and round 3 (S-2): only the patient's own act is the patient's agreement
    (design §8.2 [LAW]). The patient's own route: the ABHA holder's answer. A family app: the app's answer (counts only
    on a SELF or child order). A clinic or its EHR never answers — its route refuses ``agree`` before anything happens
    (422 ABHA_DECISION_PATIENT_ONLY); this is the backstop."""
    from app.errors import ApiError as _ApiError
    from app.orders.service import adult_relative
    from app.results import abha as results_abha
    if evidence.patient_session_id is not None:
        await results_abha.record_by_holder(db, order, agree, verification_id=verification_id, audit=audit)
    elif order.clinic_member_id is not None:
        raise _ApiError(422, "ABHA_DECISION_PATIENT_ONLY", PATIENT_ONLY, "agree")
    else:
        try:
            async with db.begin_nested():
                await results_abha.record_for_app(db, order, agree, api_key_id=evidence.api_key_id,
                                                  declared_actor=evidence.declared_actor, audit=audit,
                                                  deny_if_holder_decided=adult_relative(order),
                                                  question_version=question_version)
        except _ApiError as refused:
            if refused.code != "PHONE_HOLDER_DECIDED":
                raise              # the holder answered through the order's link: the app's answer is not recorded


#: Review round 3 (S-2): what a clinic or its EHR is told when it sends an ABHA decision.
PATIENT_ONLY = ("Only the patient decides whether the results of this order are added to their ABHA record — on their "
                "results link (POST /api/v1/patient/order/abha), in their ABHA app, or through the family app on its "
                "own orders. Nothing was recorded and the code was not used: send the confirmation again without "
                "\"agree\" (add \"ask_patient\": true to text the patient their results link, where the question is).")


def evidence_for_patient(patient: Any) -> VerifyEvidence:
    return VerifyEvidence(patient_session_id=patient.session_id, audit={
        "actor_key_id": None, "actor_type": "LINK", "actor_user_id": f"patient_link:{patient.link_id}",
        "member_id": None})


def evidence_for_member(caller: Any) -> VerifyEvidence:
    return VerifyEvidence(api_key_id=caller.key_id, declared_actor=caller.actor_user_id,
                          member_session_id=caller.session_id, sender_member_id=caller.member_id, audit={
                              "actor_key_id": caller.key_id, "actor_type": caller.actor_type,
                              "actor_user_id": caller.actor_user_id, "member_id": caller.member_id})
