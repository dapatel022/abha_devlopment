"""Dues, grace and reminders (plan 07, P7-17..P7-19).

★ balance = invoices − credit notes − payments + reversed payments. "Oldest unpaid" applies the money first-in,
  first-out across the lab's invoices (by issue time, then number). Credit notes are not matched to their own invoice
  for this (FIFO only; P7-17 cost).
★ Stages: CLEAR (balance ≤ 0), DUE, OVERDUE (today in India > due date of the oldest unpaid invoice), PAST_GRACE
  (today > that due date + BILLING_GRACE_DAYS). "Today" is the DATABASE's India date (one seam, ``_clock_today``).
★ Unpaid dues change NOTHING a doctor, a patient or the lab list relies on (P7-18): this module is read by the operator,
  the lab's own view and the reminders — never by the order, result, list or messaging paths.
★ Reminders: at most one of each kind per invoice (unique row), to the lab's contact; no contact → NO_CONTACT,
  recorded and never counted as sent (DONT-DO #48).
"""

from __future__ import annotations

import enum
import uuid
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import BigInteger, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing.models import (
    BillingReminder,
    CreditNote,
    DocumentKind,
    LabBillingAccount,
    Payment,
    PaymentKind,
    ReminderKind,
    ReminderOutcome,
    Statement,
)
from app.billing.money import day_label, format_inr, month_label
from app.billing.plans import india_today, take_billing_lock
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


async def _money_applied(db: AsyncSession, lab_id: uuid.UUID) -> int:
    credits = (await db.execute(select(func.coalesce(func.sum(CreditNote.total_paise), 0).cast(BigInteger))
                                .where(CreditNote.lab_member_id == lab_id))).scalar_one()
    paid = (await db.execute(select(func.coalesce(func.sum(Payment.amount_paise), 0).cast(BigInteger)).where(
        Payment.lab_member_id == lab_id, Payment.kind == PaymentKind.PAYMENT))).scalar_one()
    reversed_ = (await db.execute(select(func.coalesce(func.sum(Payment.amount_paise), 0).cast(BigInteger)).where(
        Payment.lab_member_id == lab_id, Payment.kind == PaymentKind.REVERSAL))).scalar_one()
    return credits + paid - reversed_


async def unpaid_by_invoice(db: AsyncSession, lab_id: uuid.UUID) -> list[tuple[Statement, int]]:
    """Each invoice with what is still unpaid on it, money applied first-in, first-out."""
    left = await _money_applied(db, lab_id)
    out = []
    for invoice in await _invoices(db, lab_id):
        covered = min(max(left, 0), invoice.total_paise)
        left -= covered
        out.append((invoice, invoice.total_paise - covered))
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
    invoices = await unpaid_by_invoice(db, lab_id)
    balance = sum(i.total_paise for i, _u in invoices) - await _money_applied(db, lab_id)
    oldest = next((i for i, unpaid in invoices if unpaid > 0), None) if balance > 0 else None
    due_on = oldest.due_on if oldest is not None else None
    return Dues(balance, _stage(balance, due_on, today), oldest.id if oldest else None, due_on)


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


async def _remind(db: AsyncSession, invoice: Statement, kind: ReminderKind, unpaid: int) -> str:
    """Queue one reminder of ``kind`` for ``invoice`` (the caller checked it is not there yet). Returns the outcome."""
    from app.members.models import Channel, Member
    from app.messaging import templates
    from app.messaging.models import MessageTemplate
    from app.messaging.service import queue_message
    from app.security import crypto
    lab = await db.get(Member, invoice.lab_member_id)
    month = month_label(invoice.billing_month)
    if kind == ReminderKind.STATEMENT_ISSUED:
        template = MessageTemplate.BILLING_STATEMENT_ISSUED
        text = templates.billing_statement_issued(_network_name(), month, format_inr(invoice.total_paise),
                                                  day_label(invoice.due_on))
    elif kind == ReminderKind.OVERDUE:
        template = MessageTemplate.BILLING_OVERDUE
        text = templates.billing_overdue(_network_name(), format_inr(unpaid), month, day_label(invoice.due_on))
    else:
        template = MessageTemplate.BILLING_PAST_GRACE
        text = templates.billing_past_grace(_network_name(), format_inr(unpaid), month,
                                            get_settings().BILLING_GRACE_DAYS)
    channel, destination = None, None
    if lab.contact_channel is not None and lab.contact_channel.is_phone and lab.contact_phone_encrypted:
        channel, destination = Channel.SMS, crypto.decrypt(lab.contact_phone_encrypted)
    elif lab.contact_email_encrypted:
        channel, destination = Channel.EMAIL, crypto.decrypt(lab.contact_email_encrypted)
    if destination is None:
        db.add(BillingReminder(statement_id=invoice.id, kind=kind, outcome=ReminderOutcome.NO_CONTACT))
        await db.flush()
        return "NO_CONTACT"
    message = await queue_message(db, template=template, channel=channel, destination=destination, body=text)
    db.add(BillingReminder(statement_id=invoice.id, kind=kind, outcome=ReminderOutcome.QUEUED, message_id=message.id))
    await db.flush()
    return "QUEUED"


async def send_due_reminders(db: AsyncSession, *, today: date | None = None) -> dict[str, int]:
    """One reminder of each kind per invoice: STATEMENT_ISSUED once; OVERDUE once when it is the lab's oldest unpaid
    invoice and today > due date; PAST_GRACE once when it is still unpaid and today > due date + grace."""
    await take_billing_lock(db)                     # one reminder pass at a time: check-then-insert is safe
    today = today or await _clock_today(db)
    grace = timedelta(days=get_settings().BILLING_GRACE_DAYS)
    counts = {"QUEUED": 0, "NO_CONTACT": 0}
    sent = {(r.statement_id, ReminderKind(r.kind)) for r in (await db.execute(
        select(BillingReminder.statement_id, BillingReminder.kind))).all()}
    labs = (await db.execute(select(Statement.lab_member_id).where(Statement.kind != DocumentKind.STATEMENT)
                             .distinct().order_by(Statement.lab_member_id))).scalars().all()
    for lab_id in labs:
        invoices = await unpaid_by_invoice(db, lab_id)
        oldest = next((i.id for i, unpaid in invoices if unpaid > 0), None)
        for invoice, unpaid in invoices:
            due = []
            if (invoice.id, ReminderKind.STATEMENT_ISSUED) not in sent:
                due.append(ReminderKind.STATEMENT_ISSUED)
            if unpaid > 0 and invoice.id == oldest and today > invoice.due_on \
                    and (invoice.id, ReminderKind.OVERDUE) not in sent:
                due.append(ReminderKind.OVERDUE)
            if unpaid > 0 and today > invoice.due_on + grace and (invoice.id, ReminderKind.PAST_GRACE) not in sent:
                due.append(ReminderKind.PAST_GRACE)
            for kind in due:
                counts[await _remind(db, invoice, kind, unpaid)] += 1
    return counts
