"""Payments (plan 07, P7-16): a provider-agnostic port with ONE write path, ``record_payment``.

★ Release 1 has ``ManualProvider``: the operator records a bank transfer, UPI payment or cheque with its reference
  (design §9.3: "payment is collected outside the system and the operator marks it paid"). There is NO public payment
  webhook route and NO online collection (design §2 non-goal; OD7-8).
★ ``FakeProvider`` (signed test notices) exists for local and test only; ``get_provider`` refuses it elsewhere, as the
  settings do.
★ Idempotent by (provider, lab, method, reference): the same reference with the same amount is the same payment; with a
  different amount it is refused (409). A bounced payment gets a NEW ``REVERSAL`` row, never an edit.
★ Review round 1 (K-7): a reference whose payment was REVERSED is free again — a re-presented cheque is a NEW payment
  (``occurrence`` + 1; the database allows it only when every earlier payment with that reference was reversed).
★ Review round 1 (K-3): recording and reversing take BILLING_LOCK first — the same lock as the NON_PAYMENT gate, the
  reminder pass, statements and waivers — so nothing reads a balance while a payment is half-written (DONT-DO #61).
★ Review round 1 (security M-2, owner Q-2): the reference passes the identifier check of order free text.
★ Review round 2 (L-6, spec M-2): for UPI, bank transfers (NEFT/IMPS/RTGS) and cheques the reference is a bank or UPI
  transaction number — a 12-digit run is accepted as the bank shows it (no Aadhaar check); phone numbers are still
  refused. Other methods (TDS certificates, a provider) keep the Aadhaar checks, including a bare 12-digit run.
  Security M-2: an ABHA-number shape (14 digits, bare or 2-4-4-4) is refused for every method.
★ Review round 2 (data M-2): idempotent per (provider, lab, METHOD, reference): another lab's cheque with the same
  number, or a TDS certificate typed like a bank reference, is a different payment.
★ Review round 2 (data M-3): recording and reversing take the LAB's billing lock (``take_lab_billing_lock``).
★ The reference is stored on the payment row only — never in a log, an audit detail or an outbox payload.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import uuid
from collections.abc import Mapping
from datetime import date
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import exists, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.audit.service import AuditService, actor_handle, record_for
from app.billing.models import Payment, PaymentKind, PaymentMethod, PaymentReversalReason
from app.config import get_settings
from app.errors import ApiError
from app.members.models import Member, MemberKind

REFERENCE = re.compile(r"[A-Za-z0-9/_.-]{1,64}")     # fullmatch (DONT-DO #11); the database checks the same
TWELVE_DIGITS = re.compile(r"(?<![0-9])[0-9]{12}(?![0-9])")
#: Review round 2 (security M-2): an ABHA number — 14 digits, bare or written 2-4-4-4 with any separator people type.
ABHA_NUMBER = re.compile(r"(?<![0-9])(?:[0-9]{14}|[0-9]{2}[^0-9A-Za-z]{1,3}[0-9]{4}[^0-9A-Za-z]{1,3}[0-9]{4}"
                         r"[^0-9A-Za-z]{1,3}[0-9]{4})(?![0-9])")
_NO_DIGITS = str.maketrans("0123456789", "ghijklmnop")
#: TEST-ONLY signing secret of FakeProvider (local/test). Not a credential: nothing real is ever signed with it.
FAKE_PROVIDER_SECRET = b"order-network-fake-payment-provider-test-only"


class InvalidNotice(Exception):
    """A payment notice that cannot be trusted (bad signature, wrong shape, or a provider that takes none)."""


class PaymentNotice(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str
    provider_ref: str
    lab_id: uuid.UUID
    amount_paise: int
    received_on: date
    method: PaymentMethod


class PaymentRequest(BaseModel):
    provider: str
    provider_ref: str | None
    instructions: str
    pay_url: str | None


class PaymentProvider(Protocol):
    name: str

    async def request_payment(self, *, lab_id: uuid.UUID, statement_id: uuid.UUID, amount_paise: int
                              ) -> PaymentRequest: ...

    def verify_notice(self, headers: Mapping[str, str], body: bytes) -> PaymentNotice: ...


class ManualProvider:
    name = "manual"

    async def request_payment(self, *, lab_id: uuid.UUID, statement_id: uuid.UUID, amount_paise: int
                              ) -> PaymentRequest:
        return PaymentRequest(provider=self.name, provider_ref=None, pay_url=None,
                              instructions="Pay by bank transfer, UPI or cheque quoting the invoice number; the "
                                           "network records the payment when it arrives.")

    def verify_notice(self, headers: Mapping[str, str], body: bytes) -> PaymentNotice:
        raise InvalidNotice("manual payments are recorded by the operator")


class FakeProvider:
    """Local/test only: notices signed with ``FAKE_PROVIDER_SECRET`` (HMAC-SHA256, hex, header X-Fake-Signature)."""
    name = "fake"

    async def request_payment(self, *, lab_id: uuid.UUID, statement_id: uuid.UUID, amount_paise: int
                              ) -> PaymentRequest:
        # letters only (review round 2): a random hex's digit runs could look like an Aadhaar or ABHA number
        return PaymentRequest(provider=self.name, provider_ref=f"fake_{uuid.uuid4().hex.translate(_NO_DIGITS)}",
                              pay_url=None,
                              instructions="Test provider: no money moves.")

    def verify_notice(self, headers: Mapping[str, str], body: bytes) -> PaymentNotice:
        given = next((v for k, v in headers.items() if k.lower() == "x-fake-signature"), None)
        expected = hmac.new(FAKE_PROVIDER_SECRET, body, hashlib.sha256).hexdigest()
        if not given or not hmac.compare_digest(given, expected):
            raise InvalidNotice("signature does not match")
        try:
            notice = PaymentNotice(**json.loads(body))
        except (ValueError, ValidationError, TypeError):
            raise InvalidNotice("not a payment notice") from None
        if notice.provider != self.name:
            raise InvalidNotice("notice from another provider")
        return notice


def get_provider() -> PaymentProvider:
    settings = get_settings()
    if settings.PAYMENT_PROVIDER == "fake":
        if settings.ENVIRONMENT not in ("local", "test"):
            raise RuntimeError("the fake payment provider runs only in local and test")
        return FakeProvider()
    return ManualProvider()


async def _lab(db: AsyncSession, lab_id: uuid.UUID) -> Member:
    member = await db.get(Member, lab_id)
    if member is None or member.kind != MemberKind.LAB:
        raise ApiError(404, "LAB_NOT_FOUND", "No lab with this id", "lab_id")
    return member


def _conflict() -> ApiError:
    return ApiError(409, "PAYMENT_REFERENCE_CONFLICT",
                    "This reference is already recorded for this lab and method with a different amount", "reference")


async def _existing(db: AsyncSession, notice: PaymentNotice) -> Payment | None:
    """The LIVE payment with this (provider, lab, method, reference) — none, if every one was reversed."""
    reversal = aliased(Payment)
    return (await db.execute(select(Payment).where(
        Payment.provider == notice.provider, Payment.lab_member_id == notice.lab_id, Payment.method == notice.method,
        Payment.provider_ref == notice.provider_ref, Payment.kind == PaymentKind.PAYMENT,
        ~exists().where(reversal.reverses_payment_id == Payment.id)).order_by(Payment.occurrence.desc()).limit(1))
    ).scalar_one_or_none()


#: Review round 2 (L-6): methods whose reference is a bank or UPI transaction number (12-digit runs are normal there).
BANK_REFERENCE_METHODS = frozenset({PaymentMethod.UPI, PaymentMethod.BANK_TRANSFER, PaymentMethod.CHEQUE})


def refuse_identifiers_in_reference(value: str, method: PaymentMethod | None = None) -> None:
    from app.orders.service import refuse_identifiers_in_text
    if ABHA_NUMBER.search(value):
        raise ApiError(422, "IDENTIFIER_IN_TEXT", "Fourteen digits look like an ABHA number; never type one here",
                       "reference")
    bank = method in BANK_REFERENCE_METHODS
    refuse_identifiers_in_text(value, "reference", aadhaar=not bank)
    if not bank and TWELVE_DIGITS.search(value):
        raise ApiError(422, "IDENTIFIER_IN_TEXT",
                       "Twelve digits in a row look like an Aadhaar number; type the reference with its separators",
                       "reference")


async def record_payment(db: AsyncSession, notice: PaymentNotice, *, actor_type: str, actor: str,
                         caller: Any = None) -> tuple[Payment, bool]:
    """THE ONE write path for money received. Returns (row, created)."""
    from app.billing.plans import take_lab_billing_lock
    if notice.amount_paise <= 0:
        raise ApiError(422, "AMOUNT_INVALID", "A payment is a positive number of paise", "amount_paise")
    if not REFERENCE.fullmatch(notice.provider_ref):
        raise ApiError(422, "REFERENCE_INVALID", "A reference is 1-64 characters of A-Z a-z 0-9 / _ . -", "reference")
    refuse_identifiers_in_reference(notice.provider_ref, notice.method)
    await take_lab_billing_lock(db, notice.lab_id)
    await _lab(db, notice.lab_id)
    found = await _existing(db, notice)
    if found is not None:
        if found.amount_paise != notice.amount_paise:
            raise _conflict()
        return found, False
    row = Payment(lab_member_id=notice.lab_id, kind=PaymentKind.PAYMENT, amount_paise=notice.amount_paise,
                  method=notice.method, provider=notice.provider, provider_ref=notice.provider_ref,
                  received_on=notice.received_on, recorded_by_actor_type=actor_type, recorded_by=actor)
    try:
        async with db.begin_nested():
            db.add(row)
            await db.flush()
    except IntegrityError:          # the same reference recorded concurrently (DONT-DO #27)
        found = await _existing(db, notice)
        if found is None or found.amount_paise != notice.amount_paise:
            raise _conflict() from None
        return found, False
    detail = {"payment_id": row.id, "amount_paise": row.amount_paise, "method": row.method.value}
    if caller is not None:
        await record_for(db, caller, action="billing.payment_recorded", subject_type="payment", subject_id=row.id,
                         member_id=row.lab_member_id, detail=detail)
    else:
        await AuditService(db).record(actor_key_id=None, actor_type=actor_type, actor_user_id=actor,
                                      action="billing.payment_recorded", subject_type="payment",
                                      subject_id=str(row.id), member_id=row.lab_member_id, detail=detail)
    return row, True


async def reverse_payment(db: AsyncSession, payment_id: uuid.UUID, *, reason: PaymentReversalReason, caller: Any
                          ) -> Payment:
    from app.billing.plans import india_today, take_lab_billing_lock
    found = await db.get(Payment, payment_id)       # which lab — then its lock, then read it again (DONT-DO #61)
    if found is None:
        raise ApiError(404, "PAYMENT_NOT_FOUND", "No payment with this id", "payment_id")
    await take_lab_billing_lock(db, found.lab_member_id)
    # No FOR UPDATE: payments are append-only (no UPDATE grant); the unique index on reverses_payment_id is the guard.
    original = await db.get(Payment, payment_id)
    if original.kind != PaymentKind.PAYMENT:
        raise ApiError(409, "NOT_A_PAYMENT", "A reversal cannot itself be reversed", "payment_id")
    already = (await db.execute(select(Payment.id).where(Payment.reverses_payment_id == payment_id))).first()
    if already is not None:
        raise ApiError(409, "ALREADY_REVERSED", "This payment was already reversed", "payment_id")
    row = Payment(lab_member_id=original.lab_member_id, kind=PaymentKind.REVERSAL, amount_paise=original.amount_paise,
                  method=original.method, provider=original.provider, provider_ref=original.provider_ref,
                  received_on=await india_today(db), reverses_payment_id=original.id, reversal_reason=reason,
                  recorded_by_actor_type=caller.actor_type, recorded_by=actor_handle(caller))
    try:
        async with db.begin_nested():
            db.add(row)
            await db.flush()
    except IntegrityError:          # reversed concurrently (DONT-DO #27)
        raise ApiError(409, "ALREADY_REVERSED", "This payment was already reversed", "payment_id") from None
    await record_for(db, caller, action="billing.payment_reversed", subject_type="payment", subject_id=row.id,
                     member_id=row.lab_member_id, detail={"payment_id": row.id, "reverses_payment_id": original.id,
                                                          "amount_paise": row.amount_paise, "reason": reason.value})
    return row


async def record_tds_awaited(db: AsyncSession, lab_id: uuid.UUID, *, amount_paise: int, financial_year: str,
                             quarter: int, caller: Any):
    """Review round 2 (spec M-5): the operator's "TDS deducted, certificate awaited" (append-only, audited — the amount
    and the quarter only). The lab's billing lock first, as for every write about one lab's money."""
    from app.billing.models import TdsAwaited
    from app.billing.plans import take_lab_billing_lock
    if int(financial_year[5:7]) != (int(financial_year[:4]) + 1) % 100:
        raise ApiError(422, "FINANCIAL_YEAR_INVALID", "A financial year is written like 2026-27", "financial_year")
    await take_lab_billing_lock(db, lab_id)
    await _lab(db, lab_id)
    row = TdsAwaited(lab_member_id=lab_id, amount_paise=amount_paise, financial_year=financial_year, quarter=quarter,
                     recorded_by_actor_type=caller.actor_type, recorded_by=actor_handle(caller))
    db.add(row)
    await db.flush()
    await record_for(db, caller, action="billing.tds_awaited_recorded", subject_type="tds_awaited", subject_id=row.id,
                     member_id=lab_id, detail={"tds_awaited_id": row.id, "amount_paise": amount_paise,
                                               "financial_year": financial_year, "quarter": quarter})
    return row
