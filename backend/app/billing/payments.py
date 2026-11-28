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
★ Review round 2 (data M-2), REVISED in round 3 (N-4): idempotent per (lab, reference CLASS, NORMALISED reference) among
  live payments. Two classes: money transfers (UPI, bank transfers, cheques, a provider) and TDS certificates; the
  reference compared without spaces, dashes, dots and slashes, in upper case. One bank transfer recorded under UPI and
  again under BANK_TRANSFER (or typed "utr.qz/1" and "UTR-QZ-1") is ONE payment (200, the existing one; another amount →
  409); another lab's cheque with the same number, or a TDS certificate typed like a bank reference, is a different
  payment. The database enforces the same key (migration 0056).
★ Review round 3 (spec M-6): a 12-digit bank reference starting "91" followed by 6–9 is a transaction reference (UPI
  RRNs of days 160–199 of 2029), not a phone number — unless it is written as one ("+91", a phone word, "91" apart).
★ Review round 3 (N-3 / data M-1): a TDS certificate names its financial year and quarter; "TDS awaited" is for an
  approved lab, the current or previous financial year, a quarter that has started and has no certificate yet, and no
  more than the lab owes; a hold is withdrawn by an audited cancel row (``cancel_tds_awaited``).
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
_NO_SEPARATORS = str.maketrans("", "", " -./")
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
    #: Review round 3 (data M-1): a TDS certificate's financial year ("2026-27") and quarter (1–4); None otherwise.
    tds_financial_year: str | None = None
    tds_quarter: int | None = None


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
                    "This reference is already recorded for this lab with a different amount", "reference")


def reference_class(method: PaymentMethod) -> str:
    """Review round 3 (N-4): MONEY (every way money arrives) or TDS (a TDS certificate) — as the database computes it."""
    return "TDS" if method == PaymentMethod.TDS_DEDUCTED else "MONEY"


def normalise_reference(value: str) -> str:
    """Review round 3 (N-4): without spaces, dashes, dots and slashes, upper case — as the database computes it."""
    return value.translate(_NO_SEPARATORS).upper()


async def _existing(db: AsyncSession, notice: PaymentNotice) -> Payment | None:
    """The LIVE payment with this (lab, reference class, normalised reference) — none, if every one was reversed."""
    reversal = aliased(Payment)
    return (await db.execute(select(Payment).where(
        Payment.lab_member_id == notice.lab_id, Payment.ref_class == reference_class(notice.method),
        Payment.ref_normalised == normalise_reference(notice.provider_ref), Payment.kind == PaymentKind.PAYMENT,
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
    refuse_identifiers_in_text(value, "reference", aadhaar=not bank, bank_reference=bank)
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
    _check_tds_quarter(notice)
    await take_lab_billing_lock(db, notice.lab_id)
    await _lab(db, notice.lab_id)
    found = await _existing(db, notice)
    if found is not None:
        if found.amount_paise != notice.amount_paise:
            raise _conflict()
        return found, False
    row = Payment(lab_member_id=notice.lab_id, kind=PaymentKind.PAYMENT, amount_paise=notice.amount_paise,
                  method=notice.method, provider=notice.provider, provider_ref=notice.provider_ref,
                  received_on=notice.received_on, recorded_by_actor_type=actor_type, recorded_by=actor,
                  tds_financial_year=notice.tds_financial_year, tds_quarter=notice.tds_quarter)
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
                  recorded_by_actor_type=caller.actor_type, recorded_by=actor_handle(caller),
                  tds_financial_year=original.tds_financial_year, tds_quarter=original.tds_quarter)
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


def _fy_shape(financial_year: str) -> None:
    if int(financial_year[5:7]) != (int(financial_year[:4]) + 1) % 100:
        raise ApiError(422, "FINANCIAL_YEAR_INVALID", "A financial year is written like 2026-27", "financial_year")


def _check_tds_quarter(notice: PaymentNotice) -> None:
    """Data M-1: a TDS certificate names the financial year and quarter it covers; no other method names one."""
    named = notice.tds_financial_year is not None or notice.tds_quarter is not None
    if notice.method != PaymentMethod.TDS_DEDUCTED:
        if named:
            raise ApiError(422, "TDS_QUARTER_NOT_FOR_METHOD", "Only a TDS certificate names a financial year and "
                           "quarter", "tds_quarter")
        return
    if notice.tds_financial_year is None or notice.tds_quarter is None:
        raise ApiError(422, "TDS_QUARTER_REQUIRED", "A TDS certificate names its financial year and quarter",
                       "tds_quarter")
    _fy_shape(notice.tds_financial_year)


def financial_year_of(day: date) -> str:
    start = day.year if day.month >= 4 else day.year - 1
    return f"{start}-{(start + 1) % 100:02d}"


def quarter_start(financial_year: str, quarter: int) -> date:
    year = int(financial_year[:4])
    return date(year + 1, 1, 1) if quarter == 4 else date(year, {1: 4, 2: 7, 3: 10}[quarter], 1)


async def _live_certificate(db: AsyncSession, lab_id: uuid.UUID, financial_year: str, quarter: int) -> bool:
    reversal = aliased(Payment)
    return (await db.execute(select(exists().where(
        Payment.lab_member_id == lab_id, Payment.kind == PaymentKind.PAYMENT,
        Payment.method == PaymentMethod.TDS_DEDUCTED, Payment.tds_financial_year == financial_year,
        Payment.tds_quarter == quarter, ~exists().where(reversal.reverses_payment_id == Payment.id))))).scalar_one()


async def record_tds_awaited(db: AsyncSession, lab_id: uuid.UUID, *, amount_paise: int, financial_year: str,
                             quarter: int, caller: Any):
    """Review round 2 (spec M-5): the operator's "TDS deducted, certificate awaited" (append-only, audited — the amount
    and the quarter only). The lab's billing lock first, as for every write about one lab's money.

    Review round 3 (N-3, data M-1; the database checks the same, migration 0056): an APPROVED lab; the current or the
    previous India financial year; a quarter that has started; a quarter without a certificate yet; and no more than
    the lab owes at that moment."""
    from app.billing.dues import unpaid_by_invoice
    from app.billing.models import TdsAwaited
    from app.billing.plans import india_today, not_approved, take_lab_billing_lock
    from app.members.models import VerificationStatus
    _fy_shape(financial_year)
    await take_lab_billing_lock(db, lab_id)
    lab = await _lab(db, lab_id)
    if lab.verification_status != VerificationStatus.APPROVED:
        raise not_approved()
    today = await india_today(db)
    current = financial_year_of(today)
    if financial_year not in (current, financial_year_of(date(today.year - 1, today.month, 1))):
        raise ApiError(422, "FINANCIAL_YEAR_NOT_ALLOWED", "TDS awaited is for the current or the previous financial "
                       "year", "financial_year")
    if quarter_start(financial_year, quarter) > today:
        raise ApiError(422, "QUARTER_NOT_STARTED", "That quarter has not started yet", "quarter")
    if await _live_certificate(db, lab_id, financial_year, quarter):
        raise ApiError(409, "TDS_CERTIFICATE_RECORDED", "A TDS certificate is already recorded for that quarter",
                       "quarter")
    if amount_paise > sum(left for _invoice, left in await unpaid_by_invoice(db, lab_id)):
        raise ApiError(422, "TDS_AMOUNT_TOO_LARGE", "TDS awaited is no more than the lab owes now", "amount_paise")
    row = TdsAwaited(lab_member_id=lab_id, amount_paise=amount_paise, financial_year=financial_year, quarter=quarter,
                     recorded_by_actor_type=caller.actor_type, recorded_by=actor_handle(caller))
    db.add(row)
    await db.flush()
    await record_for(db, caller, action="billing.tds_awaited_recorded", subject_type="tds_awaited", subject_id=row.id,
                     member_id=lab_id, detail={"tds_awaited_id": row.id, "amount_paise": amount_paise,
                                               "financial_year": financial_year, "quarter": quarter})
    return row


async def cancel_tds_awaited(db: AsyncSession, tds_awaited_id: uuid.UUID, *, caller: Any):
    """Review round 3 (N-3): the operator withdraws a mistaken hold — a CANCEL ROW (the table stays append-only),
    audited; the money ages again at once. Returns (the hold, the cancel row)."""
    from app.billing.models import TdsAwaited
    from app.billing.plans import take_lab_billing_lock
    found = await db.get(TdsAwaited, tds_awaited_id)
    if found is None or found.cancels_id is not None:
        raise ApiError(404, "TDS_AWAITED_NOT_FOUND", "No TDS hold with this id", "tds_awaited_id")
    await take_lab_billing_lock(db, found.lab_member_id)

    def already() -> ApiError:
        return ApiError(409, "TDS_AWAITED_ALREADY_CANCELLED", "This TDS hold was already cancelled", "tds_awaited_id")
    if (await db.execute(select(TdsAwaited.id).where(TdsAwaited.cancels_id == found.id))).first() is not None:
        raise already()
    row = TdsAwaited(lab_member_id=found.lab_member_id, amount_paise=found.amount_paise,
                     financial_year=found.financial_year, quarter=found.quarter, cancels_id=found.id,
                     recorded_by_actor_type=caller.actor_type, recorded_by=actor_handle(caller))
    try:
        async with db.begin_nested():
            db.add(row)
            await db.flush()
    except IntegrityError:          # cancelled concurrently (unique cancels_id, DONT-DO #27)
        raise already() from None
    await record_for(db, caller, action="billing.tds_awaited_cancelled", subject_type="tds_awaited",
                     subject_id=found.id, member_id=found.lab_member_id,
                     detail={"tds_awaited_id": found.id, "cancel_id": row.id, "amount_paise": found.amount_paise})
    return found, row
