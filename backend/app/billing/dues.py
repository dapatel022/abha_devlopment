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
  not affected" is promised only while suspension for non-payment is switched off. Review round 3 (spec M-7): every
  billing text names the network's support phone / email when set, else "contact the network team" (never an API).
★ Review round 3 (N-1): the ₹1 floor (BILLING_MIN_DUE_PAISE) is applied to the money each stage CHASES, never to the
  lab's total (``chase``): PAST_GRACE (stage, text, NON_PAYMENT gate) only when the money past due date + grace is at
  least the floor; OVERDUE only when the money past its due date is; otherwise DUE. A text never names an amount under
  the floor ("a further ₹Y is overdue" is dropped when Y is under it). Paise left by round-rupee payments on an older
  invoice never age once a newer invoice exists.
★ Review round 3 (N-3 / data M-1): a TDS hold is settled by a certificate of ITS financial year and quarter (never by the
  order the rows were recorded in); a cancelled hold holds nothing; the hold and its end show in the summaries and the
  dues list (``Dues.tds_held_paise`` / ``tds_held_until`` / ``stage_note``).
★ Review round 3 (data M-3): a lab whose reminders fail is skipped (savepoint), its id and the error's class logged and
  counted (``FAILED``); every later lab is still reminded (DONT-DO #41).
"""

from __future__ import annotations

import enum
import logging
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta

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
from app.errors import describe_exception

logger = logging.getLogger(__name__)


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
    #: Review round 3 (N-3): TDS awaiting its certificate (it does not age until ``tds_held_until``, the earliest end
    #: among the holds still holding money) and a code explaining the stage: TDS_AWAITED, BELOW_MINIMUM or None.
    tds_held_paise: int = 0
    tds_held_until: date | None = None
    stage_note: str | None = None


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


@dataclass
class TdsHold:
    """One "TDS awaited" row as the operator sees it (review round 3): cancelled or not, what its quarter's certificates
    settled, what it still holds today and until when."""
    id: uuid.UUID
    lab_id: uuid.UUID
    amount_paise: int
    financial_year: str
    quarter: int
    recorded_at: datetime
    held_until: date
    cancelled: bool
    cancel_id: uuid.UUID | None
    certified_paise: int = 0
    held_paise: int = 0


async def tds_holds(db: AsyncSession, lab_id: uuid.UUID, today: date) -> list[TdsHold]:
    """Every hold of the lab, oldest first. Review round 3 (data M-1): a certificate (a LIVE ``TDS_DEDUCTED`` payment)
    settles the holds of ITS financial year and quarter only — oldest hold first, whatever the order the rows were
    recorded in; a cancelled hold holds nothing; a hold holds nothing after its window's last day (inclusive)."""
    rows = list((await db.execute(select(TdsAwaited).where(TdsAwaited.lab_member_id == lab_id)
                                  .order_by(TdsAwaited.recorded_at, TdsAwaited.id))).scalars())
    cancels = {row.cancels_id: row.id for row in rows if row.cancels_id is not None}
    holds = [TdsHold(row.id, row.lab_member_id, row.amount_paise, row.financial_year, row.quarter, row.recorded_at,
                     tds_held_until(row.financial_year, row.quarter), row.id in cancels, cancels.get(row.id))
             for row in rows if row.cancels_id is None]
    if not holds:
        return []
    reversal = aliased(Payment)
    certified: dict[tuple[str, int], int] = {}
    for fy, quarter, amount in (await db.execute(
            select(Payment.tds_financial_year, Payment.tds_quarter, Payment.amount_paise).where(
                Payment.lab_member_id == lab_id, Payment.kind == PaymentKind.PAYMENT,
                Payment.method == PaymentMethod.TDS_DEDUCTED, Payment.tds_financial_year.is_not(None),
                ~exists().where(reversal.reverses_payment_id == Payment.id)))).all():
        certified[(fy, quarter)] = certified.get((fy, quarter), 0) + amount
    for hold in holds:
        if hold.cancelled:
            continue
        left = certified.get((hold.financial_year, hold.quarter), 0)
        hold.certified_paise = min(left, hold.amount_paise)
        certified[(hold.financial_year, hold.quarter)] = left - hold.certified_paise
        if today <= hold.held_until:
            hold.held_paise = hold.amount_paise - hold.certified_paise
    return holds


async def tds_held(db: AsyncSession, lab_id: uuid.UUID, today: date) -> tuple[int, date | None]:
    """(TDS still held today, the earliest end among the holds still holding money)."""
    holding = [h for h in await tds_holds(db, lab_id, today) if h.held_paise > 0]
    return sum(h.held_paise for h in holding), min((h.held_until for h in holding), default=None)


def ageing(unpaid: list[tuple[Statement, int]], held: int) -> list[tuple[Statement, int]]:
    """What AGES on each invoice: the unpaid amounts less ``held`` (TDS awaiting its certificate), oldest first."""
    out = []
    for invoice, left in unpaid:
        covered = min(max(held, 0), left)
        held -= covered
        out.append((invoice, left - covered))
    return out


@dataclass(frozen=True)
class Chase:
    """Review round 3 (N-1): what a lab's dues stage chases — each stage needs its OWN money to reach the floor."""
    stage: DuesStage                          # DUE, OVERDUE or PAST_GRACE (CLEAR is decided by the balance)
    overdue: list                             # (invoice, ageing paise) past their due date, oldest first
    past_grace: list                          # those also past due date + grace
    overdue_paise: int
    past_grace_paise: int
    further_paise: int                        # overdue but not yet past grace
    further_named: bool                       # "a further ₹Y is overdue" only when Y reaches the floor


def chase(aged: list, today: date) -> Chase:
    """PURE: the stage and the amounts the texts name, from what AGES on each invoice (``ageing``)."""
    settings = get_settings()
    minimum, grace = settings.BILLING_MIN_DUE_PAISE, timedelta(days=settings.BILLING_GRACE_DAYS)
    overdue = [(i, left) for i, left in aged if left > 0 and today > i.due_on]
    past_grace = [(i, left) for i, left in overdue if today > i.due_on + grace]
    overdue_paise = sum(left for _i, left in overdue)
    past_grace_paise = sum(left for _i, left in past_grace)
    if past_grace_paise >= minimum:
        stage = DuesStage.PAST_GRACE
    elif overdue_paise >= minimum:
        stage = DuesStage.OVERDUE
    else:
        stage = DuesStage.DUE
    further = overdue_paise - past_grace_paise
    return Chase(stage, overdue, past_grace, overdue_paise, past_grace_paise, further, further >= minimum)


async def dues_for(db: AsyncSession, lab_id: uuid.UUID, *, today: date | None = None) -> Dues:
    today = today or await _clock_today(db)
    unpaid = await unpaid_by_invoice(db, lab_id)
    balance = await balance_of(db, lab_id)
    oldest = next((i for i, left in unpaid if left > 0), None) if balance > 0 else None
    held, held_until = await tds_held(db, lab_id, today)
    note = None
    if balance <= 0:
        stage = DuesStage.CLEAR
    else:
        found = chase(ageing(unpaid, held), today)
        stage = found.stage
        if held > 0:
            note = "TDS_AWAITED"
        elif stage == DuesStage.DUE and found.overdue_paise > 0:
            note = "BELOW_MINIMUM"                    # under ₹1 past its due date: never chased (N-1, L-3)
    return Dues(balance, stage, oldest.id if oldest else None, oldest.due_on if oldest else None, held, held_until,
                note)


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
    found = chase(ageing(unpaid, (await tds_held(db, lab_id, today))[0]), today)
    if found.stage == DuesStage.DUE:
        return counts                             # N-1: under ₹1 past its due date never ages, never texted
    possible = settings.BILLING_NON_PAYMENT_SUSPENSION_ALLOWED
    marks = [(i, ReminderKind.PAST_GRACE) for i, _l in found.past_grace
             if (i.id, ReminderKind.PAST_GRACE) not in sent]
    if found.stage == DuesStage.PAST_GRACE and marks:
        text = templates.billing_past_grace(
            _network_name(), format_inr(found.past_grace_paise), month_label(found.past_grace[0][0].billing_month),
            settings.BILLING_GRACE_DAYS, suspension_possible=possible,
            also_overdue=format_inr(found.further_paise) if found.further_named else None, contact=contact)
        marks += [(i, ReminderKind.OVERDUE) for i, _l in found.overdue if (i.id, ReminderKind.OVERDUE) not in sent]
        counts[await _queue(db, lab_id, MessageTemplate.BILLING_PAST_GRACE, text, marks)] += 1
    elif any((i.id, ReminderKind.OVERDUE) not in sent for i, _l in found.overdue):
        oldest = found.overdue[0][0]
        text = templates.billing_overdue(_network_name(), format_inr(found.overdue_paise),
                                         month_label(oldest.billing_month), day_label(oldest.due_on),
                                         suspension_possible=possible, contact=contact)
        counts[await _queue(db, lab_id, MessageTemplate.BILLING_OVERDUE, text,
                            [(i, ReminderKind.OVERDUE) for i, _l in found.overdue
                             if (i.id, ReminderKind.OVERDUE) not in sent])] += 1
    return counts


async def send_due_reminders(db: AsyncSession, *, today: date | None = None, commit_each_lab: bool = False
                             ) -> dict[str, int]:
    """Every lab with an invoice, one at a time (``remind_lab``). The worker commits after each lab, so each lab's lock
    is held only while that lab is reminded (data M-3). A lab that fails is skipped and counted as FAILED (round 3)."""
    today = today or await _clock_today(db)
    counts = {"QUEUED": 0, "NO_CONTACT": 0, "FAILED": 0}
    labs = (await db.execute(select(Statement.lab_member_id).where(Statement.kind != DocumentKind.STATEMENT)
                             .distinct().order_by(Statement.lab_member_id))).scalars().all()
    for lab_id in labs:
        try:
            async with db.begin_nested():                 # data M-3: one lab's failure undoes only that lab's texts
                got = await remind_lab(db, lab_id, today=today)
        except Exception as exc:                          # never stops the pass for the labs after it (DONT-DO #41)
            logger.error("billing reminders: lab %s skipped: %s", lab_id, describe_exception(exc))
            counts["FAILED"] += 1
            got = {}
        for outcome, n in got.items():
            counts[outcome] += n
        if commit_each_lab:
            await db.commit()
    return counts
