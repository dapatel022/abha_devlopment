"""Dues, grace and reminders (plan 07, P7-17..P7-19).

★ balance = invoices − credit notes − payments + reversed payments.
★ Review round 2 (L-7, spec M-4): what is UNPAID on an invoice = its total − ITS OWN credit notes − the payments matched
  to it; payments (net of reversals) are matched first-in, first-out (by issue time, then number) only after each
  invoice's own credit notes. A waiver or credit note on an invoice reduces THAT invoice; "paid" means paid by money.
★ Stages: CLEAR (balance ≤ 0), DUE, OVERDUE (today in India > due date of the oldest AGEING invoice), PAST_GRACE
  (today > that due date + BILLING_GRACE_DAYS). "Today" is the DATABASE's India date (one seam, ``_clock_today``).
  What AGES (review round 2): the unpaid amounts less any TDS awaiting its certificate (spec M-5, ``tds_held``, applied
  oldest first); a lab whose ageing total is below BILLING_MIN_DUE_PAISE never ages (L-3) — no texts, no suspension.
★ Unpaid dues change NOTHING a doctor, a patient or the lab list relies on (P7-18): this module is read by the operator,
  the lab's own view and the reminders — never by the order, result, list or messaging paths.
★ Reminders: at most one of each kind per invoice (unique row), to the lab's contact; no contact → NO_CONTACT,
  recorded and never counted as sent (DONT-DO #48). STATEMENT_ISSUED once per invoice, naming what is DUE on it after
  credits and payments (data M-4: "nothing is due" when a credit covers it).
★ Review round 2 (L-2): an OVERDUE text names only the money on invoices past their due date; a PAST_GRACE text only
  the money past due date + grace. ONE text per lab per pass at most: when invoices reach both stages, one PAST_GRACE text
  names both amounts. Each invoice is marked (OVERDUE / PAST_GRACE rows) once a text has named it, so a lab gets a new
  text only when an invoice newly reaches a stage — never for an invoice not yet due.
★ Review round 2 (data M-3): the pass takes each LAB's billing lock in turn (the worker commits per lab), so a payment
  for one lab never waits while another is being reminded.
★ Review round 1 (spec M-2): the overdue / past-grace wording follows BILLING_NON_PAYMENT_SUSPENSION_ALLOWED — "listing
  not affected" is promised only while suspension for non-payment is switched off. Review round 2 (spec M-7): the
  network's support phone / email are named when set; otherwise no contact details are promised.
"""

from __future__ import annotations

import enum
import uuid
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import BigInteger, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.billing.models import (
    BillingReminder,
    CreditNote,
    DocumentKind,
    LabBillingAccount,
    Payment,
    PaymentKind,
    PaymentMethod,
    ReminderKind,
    ReminderOutcome,
    Statement,
    TdsAwaited,
)
from app.billing.money import day_label, format_inr, month_label
from app.billing.plans import india_today, take_lab_billing_lock
from app.config import get_settings


class DuesStage(enum.StrEnum):
    CLEAR = "CLEAR"
    DUE = "DUE"
    OVERDUE = "OVERDUE"
    PAST_GRACE = "PAST_GRACE"


@dataclass
class Dues:
    balance_paise: int
    stage: DuesStage
    oldest_unpaid_statement_id: uuid.UUID | None
    oldest_unpaid_due_on: date | None


async def _clock_today(db: AsyncSession) -> date:
    """The one clock seam (tests freeze it): today in India by the database clock."""
    return await india_today(db)


async def _invoices(db: AsyncSession, lab_id: uuid.UUID) -> list[Statement]:
    return list((await db.execute(select(Statement).where(Statement.lab_member_id == lab_id,
                                                          Statement.kind != DocumentKind.STATEMENT)
                                  .order_by(Statement.issued_at, Statement.invoice_no))).scalars())


async def _own_credits(db: AsyncSession, lab_id: uuid.UUID) -> dict[uuid.UUID, int]:
    rows = await db.execute(select(CreditNote.against_statement_id,
                                   func.sum(CreditNote.total_paise).cast(BigInteger))
                            .where(CreditNote.lab_member_id == lab_id).group_by(CreditNote.against_statement_id))
    return {statement_id: total for statement_id, total in rows}


async def _money_received(db: AsyncSession, lab_id: uuid.UUID) -> int:
    paid = (await db.execute(select(func.coalesce(func.sum(Payment.amount_paise), 0).cast(BigInteger)).where(
        Payment.lab_member_id == lab_id, Payment.kind == PaymentKind.PAYMENT))).scalar_one()
    reversed_ = (await db.execute(select(func.coalesce(func.sum(Payment.amount_paise), 0).cast(BigInteger)).where(
        Payment.lab_member_id == lab_id, Payment.kind == PaymentKind.REVERSAL))).scalar_one()
    return paid - reversed_


async def unpaid_by_invoice(db: AsyncSession, lab_id: uuid.UUID) -> list[tuple[Statement, int]]:
    """Each invoice with what is still unpaid on it: its own credit notes first, then payments first-in, first-out."""
    credits = await _own_credits(db, lab_id)
    left = await _money_received(db, lab_id)
    out = []
    for invoice in await _invoices(db, lab_id):
        net = max(invoice.total_paise - credits.get(invoice.id, 0), 0)
        covered = min(max(left, 0), net)
        left -= covered
        out.append((invoice, net - covered))
    return out


async def balance_of(db: AsyncSession, lab_id: uuid.UUID) -> int:
    """Invoices − credit notes − money received (negative = a credit in the lab's favour)."""
    invoices = sum(i.total_paise for i in await _invoices(db, lab_id))
    return invoices - sum((await _own_credits(db, lab_id)).values()) - await _money_received(db, lab_id)


# =========================================================================== TDS awaiting its certificate (spec M-5)

#: Income-tax Rule 31A: the quarterly TDS statement (Form 26Q) is due on these days (month, day; Q4's falls in the
#: next calendar year, as Q3's does). Form 16A follows it. Accountant question Q-A13.
TDS_RETURN_DUE = {1: (0, 7, 31), 2: (0, 10, 31), 3: (1, 1, 31), 4: (1, 5, 31)}


def tds_held_until(financial_year: str, quarter: int) -> date:
    years, month, day = TDS_RETURN_DUE[quarter]
    return date(int(financial_year[:4]) + years, month, day) + timedelta(
        days=get_settings().BILLING_TDS_CERTIFICATE_GRACE_DAYS)


async def tds_held(db: AsyncSession, lab_id: uuid.UUID, today: date) -> int:
    """TDS recorded as awaiting its certificate and still inside its window, less the certificates (live TDS_DEDUCTED
    payments) recorded at or after it — matched oldest first."""
    awaited = list((await db.execute(select(TdsAwaited).where(TdsAwaited.lab_member_id == lab_id)
                                     .order_by(TdsAwaited.recorded_at, TdsAwaited.id))).scalars())
    if not awaited:
        return 0
    reversal = aliased(Payment)
    certificates = (await db.execute(select(Payment.recorded_at, Payment.amount_paise).where(
        Payment.lab_member_id == lab_id, Payment.kind == PaymentKind.PAYMENT,
        Payment.method == PaymentMethod.TDS_DEDUCTED, ~exists().where(reversal.reverses_payment_id == Payment.id))
        .order_by(Payment.recorded_at))).all()
    remaining = [row.amount_paise for row in awaited]
    for recorded_at, amount in certificates:
        for n, row in enumerate(awaited):
            if amount <= 0:
                break
            if row.recorded_at <= recorded_at and remaining[n] > 0:
                used = min(amount, remaining[n])
                remaining[n] -= used
                amount -= used
    return sum(left for row, left in zip(awaited, remaining, strict=True)
               if today <= tds_held_until(row.financial_year, row.quarter))


def ageing(unpaid: list[tuple[Statement, int]], held: int) -> list[tuple[Statement, int]]:
    """What AGES on each invoice: the unpaid amounts less ``held`` (TDS awaiting its certificate), oldest first."""
    out = []
    for invoice, left in unpaid:
        covered = min(max(held, 0), left)
        held -= covered
        out.append((invoice, left - covered))
    return out


def _stage(balance: int, due_on: date | None, today: date) -> DuesStage:
    if balance <= 0 or due_on is None:
        return DuesStage.CLEAR
    if today > due_on + timedelta(days=get_settings().BILLING_GRACE_DAYS):
        return DuesStage.PAST_GRACE
    if today > due_on:
        return DuesStage.OVERDUE
    return DuesStage.DUE


async def dues_for(db: AsyncSession, lab_id: uuid.UUID, *, today: date | None = None) -> Dues:
    today = today or await _clock_today(db)
    unpaid = await unpaid_by_invoice(db, lab_id)
    balance = await balance_of(db, lab_id)
    oldest = next((i for i, left in unpaid if left > 0), None) if balance > 0 else None
    aged = ageing(unpaid, await tds_held(db, lab_id, today))
    if balance <= 0:
        stage = DuesStage.CLEAR
    elif sum(left for _i, left in aged) < get_settings().BILLING_MIN_DUE_PAISE:
        stage = DuesStage.DUE                               # L-3: never ages (nor TDS awaiting its certificate)
    else:
        stage = _stage(balance, next(i for i, left in aged if left > 0).due_on, today)
    return Dues(balance, stage, oldest.id if oldest else None, oldest.due_on if oldest else None)


async def labs_in_stage(db: AsyncSession, stage: DuesStage | None, *, today: date | None = None
                        ) -> list[tuple[uuid.UUID, Dues]]:
    today = today or await _clock_today(db)
    out = []
    for lab_id in (await db.execute(select(LabBillingAccount.lab_member_id)
                                    .order_by(LabBillingAccount.lab_member_id))).scalars():
        found = await dues_for(db, lab_id, today=today)
        if stage is None or found.stage == stage:
            out.append((lab_id, found))
    return out


def _network_name() -> str | None:
    return get_settings().NETWORK_LEGAL_NAME


def support_contact() -> str | None:
    """Spec M-7: the network's support phone and/or email, as the texts name them (None: promise nothing)."""
    s = get_settings()
    return " or ".join(v for v in (s.NETWORK_SUPPORT_PHONE, s.NETWORK_SUPPORT_EMAIL) if v) or None


async def _queue(db: AsyncSession, lab_id: uuid.UUID, template, text: str, invoices: list[tuple[Statement, ReminderKind]]
                 ) -> str:
    """Queue ONE text to the lab's contact and mark every (invoice, kind) it covers. Returns the outcome."""
    from app.members.models import Channel, Member
    from app.messaging.service import queue_message
    from app.security import crypto
    lab = await db.get(Member, lab_id)
    channel, destination = None, None
    if lab.contact_channel is not None and lab.contact_channel.is_phone and lab.contact_phone_encrypted:
        channel, destination = Channel.SMS, crypto.decrypt(lab.contact_phone_encrypted)
    elif lab.contact_email_encrypted:
        channel, destination = Channel.EMAIL, crypto.decrypt(lab.contact_email_encrypted)
    message = None
    if destination is not None:
        message = await queue_message(db, template=template, channel=channel, destination=destination, body=text)
    for invoice, kind in invoices:
        db.add(BillingReminder(statement_id=invoice.id, kind=kind,
                               outcome=ReminderOutcome.QUEUED if message else ReminderOutcome.NO_CONTACT,
                               message_id=message.id if message else None))
    await db.flush()
    return "QUEUED" if message else "NO_CONTACT"


async def remind_lab(db: AsyncSession, lab_id: uuid.UUID, *, today: date) -> dict[str, int]:
    """One lab's reminders, under ITS billing lock (data M-3): STATEMENT_ISSUED per invoice (the net amount due, data
    M-4); then at most ONE overdue / past-grace text naming only what is truly overdue (L-2)."""
    from app.messaging import templates
    from app.messaging.models import MessageTemplate
    await take_lab_billing_lock(db, lab_id)
    settings = get_settings()
    counts = {"QUEUED": 0, "NO_CONTACT": 0}
    sent = {(r.statement_id, ReminderKind(r.kind)) for r in (await db.execute(
        select(BillingReminder.statement_id, BillingReminder.kind).join(Statement, Statement.id ==
                                                                         BillingReminder.statement_id)
        .where(Statement.lab_member_id == lab_id))).all()}
    unpaid = await unpaid_by_invoice(db, lab_id)
    contact = support_contact()
    for invoice, left in unpaid:
        if (invoice.id, ReminderKind.STATEMENT_ISSUED) not in sent:
            text = templates.billing_statement_issued(
                _network_name(), month_label(invoice.billing_month), format_inr(left) if left > 0 else None,
                day_label(invoice.due_on), invoice_total=format_inr(invoice.total_paise), contact=contact)
            counts[await _queue(db, lab_id, MessageTemplate.BILLING_STATEMENT_ISSUED, text,
                                [(invoice, ReminderKind.STATEMENT_ISSUED)])] += 1
    aged = [(i, left) for i, left in ageing(unpaid, await tds_held(db, lab_id, today)) if left > 0]
    if sum(left for _i, left in aged) < settings.BILLING_MIN_DUE_PAISE:
        return counts                                       # L-3: a balance under ₹1 never ages
    grace = timedelta(days=settings.BILLING_GRACE_DAYS)
    overdue = [(i, left) for i, left in aged if today > i.due_on]
    past_grace = [(i, left) for i, left in overdue if today > i.due_on + grace]
    only_overdue = [(i, left) for i, left in overdue if today <= i.due_on + grace]
    possible = settings.BILLING_NON_PAYMENT_SUSPENSION_ALLOWED
    marks = [(i, ReminderKind.PAST_GRACE) for i, _l in past_grace if (i.id, ReminderKind.PAST_GRACE) not in sent]
    if marks:
        also = sum(left for _i, left in only_overdue)
        text = templates.billing_past_grace(
            _network_name(), format_inr(sum(left for _i, left in past_grace)), month_label(past_grace[0][0].billing_month),
            settings.BILLING_GRACE_DAYS, suspension_possible=possible, also_overdue=format_inr(also) if also else None,
            contact=contact)
        marks += [(i, ReminderKind.OVERDUE) for i, _l in overdue if (i.id, ReminderKind.OVERDUE) not in sent]
        counts[await _queue(db, lab_id, MessageTemplate.BILLING_PAST_GRACE, text, marks)] += 1
    elif any((i.id, ReminderKind.OVERDUE) not in sent for i, _l in overdue):
        oldest = overdue[0][0]
        text = templates.billing_overdue(_network_name(), format_inr(sum(left for _i, left in overdue)),
                                         month_label(oldest.billing_month), day_label(oldest.due_on),
                                         suspension_possible=possible)
        counts[await _queue(db, lab_id, MessageTemplate.BILLING_OVERDUE, text,
                            [(i, ReminderKind.OVERDUE) for i, _l in overdue
                             if (i.id, ReminderKind.OVERDUE) not in sent])] += 1
    return counts


async def send_due_reminders(db: AsyncSession, *, today: date | None = None, commit_each_lab: bool = False
                             ) -> dict[str, int]:
    """Every lab with an invoice, one at a time (``remind_lab``). The worker commits after each lab, so each lab's lock
    is held only while that lab is reminded (data M-3)."""
    today = today or await _clock_today(db)
    counts = {"QUEUED": 0, "NO_CONTACT": 0}
    labs = (await db.execute(select(Statement.lab_member_id).where(Statement.kind != DocumentKind.STATEMENT)
                             .distinct().order_by(Statement.lab_member_id))).scalars().all()
    for lab_id in labs:
        for outcome, n in (await remind_lab(db, lab_id, today=today)).items():
            counts[outcome] += n
        if commit_each_lab:
            await db.commit()
    return counts
