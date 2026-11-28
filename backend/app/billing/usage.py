"""The usage ledger (plan 07, P7-4, P7-8..P7-11, P7-23; design §9.3).

★ WRITTEN BY A SWEEP that reads order history (``order_events``, ``order_sends``, ``orders``), never inside an order or
  result transaction: nothing on those paths imports billing, so a billing bug or lock can never fail a completion, a
  critical alert or a status change. The ledger lags by up to BILLING_SWEEP_SECONDS.
★ EXACTLY ONCE: partial unique indexes + ``ON CONFLICT DO NOTHING``; the sweep runs under BILLING_LOCK.
★ ONE DEFINITION of a billable completion: ``results.service.first_completions()`` (also behind ``completed_orders``).
  Ruling E-9: billed once, to the lab of the FIRST completion; never an order that ENDS cancelled, expired or closed
  (not performed). An order already in the ledger that later ends so gets ONE ``ORDER_COMPLETED_REVERSED`` row (same
  lab, at the order's ``status_changed_at``). Corrections, withdrawals and lab moves never write a row of their own.
★ ``API_ORDER_RECEIVED`` = one row per send of an order created through the API door (P7-4); never read from
  ``webhook_deliveries`` (its retention must not delete billing evidence).
★ ``REPORT_PUBLISHED_TO_ABHA`` (review round 1, K-6/K-9): derived by the sweep from plan 06's OWN fact,
  ``abha_publications`` (one row per report chain, the ROOT report), which the ABHA module writes with no billing
  import and no billing lock — a billing fault or lock can never delay a consented ABHA push, and the publish path can
  never deadlock with the sweep.
★ ACCOUNTS (review round 1, K-8): only for a lab that is APPROVED now, starting in ``lab_billing_start(lab)`` — the India
  month of its FIRST approval decision (audit record), else now. Review round 2 (R2-8, NB-028 closed) removed the
  ``verified_at`` fallback: migration 0055 wrote a decision record for every approved lab that had none, and a REJECT
  sets ``verified_at`` too. Review round 3 (security M-1): the database refuses an account starting after the current
  India month.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import and_, exists, func, literal, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.billing.models import LabBillingAccount, UsageEvent, UsageType
from app.billing.plans import take_billing_lock
from app.config import get_settings
from app.members.models import Member, MemberKind, VerificationStatus
from app.orders.models import Order, OrderSend
from app.orders.states import Door
from app.results.models import AbhaPublication
from app.results.service import NOT_BILLABLE_ENDS, completed_orders, first_completions

SWEEP_KEYS = ("ORDER_COMPLETED", "ORDER_COMPLETED_REVERSED", "API_ORDER_RECEIVED", "REPORT_PUBLISHED_TO_ABHA",
              "accounts")


def _usage_insert(columns: list[str], query):
    return insert(UsageEvent).from_select(columns, query).on_conflict_do_nothing()


async def sweep_usage(db: AsyncSession, *, lab_id: uuid.UUID | None = None, batch: int | None = None
                      ) -> dict[str, int]:
    """Turn order history into ledger rows: one transaction step under BILLING_LOCK (the caller commits). Returns the
    rows written per type, and the billing accounts created."""
    limit = batch or get_settings().BILLING_SWEEP_BATCH
    await take_billing_lock(db)
    counts = dict.fromkeys(SWEEP_KEYS, 0)

    # 1. an account for every lab APPROVED now, from its first approval month (P7-27; review round 1, K-8)
    labs = select(Member.id, func.lab_billing_start(Member.id)).where(
        Member.kind == MemberKind.LAB, Member.verification_status == VerificationStatus.APPROVED)
    if lab_id is not None:
        labs = labs.where(Member.id == lab_id)
    result = await db.execute(insert(LabBillingAccount).from_select(["lab_member_id", "billing_start_month"], labs)
                              .on_conflict_do_nothing())
    counts["accounts"] = result.rowcount or 0

    # 2. ORDER_COMPLETED: every first completion not in the ledger, unless the order already ended without a result
    fc = first_completions()
    done = aliased(UsageEvent)
    completed = (select(fc.c.lab_member_id, literal(UsageType.ORDER_COMPLETED.value).cast(UsageEvent.usage_type.type),
                        fc.c.order_id, fc.c.completed_at)
                 .join(Order, Order.id == fc.c.order_id)
                 .where(Order.status.not_in(NOT_BILLABLE_ENDS),
                        ~exists().where(done.order_id == fc.c.order_id,
                                        done.usage_type == UsageType.ORDER_COMPLETED))
                 .order_by(fc.c.completed_at).limit(limit))
    if lab_id is not None:
        completed = completed.where(fc.c.lab_member_id == lab_id)
    result = await db.execute(_usage_insert(["lab_member_id", "usage_type", "order_id", "occurred_at"], completed))
    counts["ORDER_COMPLETED"] = result.rowcount or 0

    # 3. ORDER_COMPLETED_REVERSED: a ledgered completion whose order has since ENDED without a result (E-9, P7-10)
    original, reversed_ = aliased(UsageEvent), aliased(UsageEvent)
    reversals = (select(original.lab_member_id,
                        literal(UsageType.ORDER_COMPLETED_REVERSED.value).cast(UsageEvent.usage_type.type),
                        original.order_id, original.id, Order.status_changed_at)
                 .join(Order, Order.id == original.order_id)
                 .where(original.usage_type == UsageType.ORDER_COMPLETED, Order.status.in_(NOT_BILLABLE_ENDS),
                        ~exists().where(reversed_.order_id == original.order_id,
                                        reversed_.usage_type == UsageType.ORDER_COMPLETED_REVERSED))
                 .order_by(Order.status_changed_at).limit(limit))
    if lab_id is not None:
        reversals = reversals.where(original.lab_member_id == lab_id)
    result = await db.execute(_usage_insert(["lab_member_id", "usage_type", "order_id", "reverses_id", "occurred_at"],
                                            reversals))
    counts["ORDER_COMPLETED_REVERSED"] = result.rowcount or 0

    # 4. API_ORDER_RECEIVED: every send of an order that came through the API door (P7-4)
    seen = aliased(UsageEvent)
    received = (select(OrderSend.lab_member_id,
                       literal(UsageType.API_ORDER_RECEIVED.value).cast(UsageEvent.usage_type.type),
                       OrderSend.order_id, OrderSend.id, OrderSend.sent_at)
                .join(Order, Order.id == OrderSend.order_id)
                .where(Order.door == Door.API,
                       ~exists().where(seen.send_id == OrderSend.id, seen.usage_type == UsageType.API_ORDER_RECEIVED))
                .order_by(OrderSend.sent_at).limit(limit))
    if lab_id is not None:
        received = received.where(OrderSend.lab_member_id == lab_id)
    result = await db.execute(_usage_insert(["lab_member_id", "usage_type", "order_id", "send_id", "occurred_at"],
                                            received))
    counts["API_ORDER_RECEIVED"] = result.rowcount or 0

    # 5. REPORT_PUBLISHED_TO_ABHA: every publication plan 06 recorded (K-6), once per report chain
    listed = aliased(UsageEvent)
    published = (select(AbhaPublication.lab_member_id,
                        literal(UsageType.REPORT_PUBLISHED_TO_ABHA.value).cast(UsageEvent.usage_type.type),
                        AbhaPublication.order_id, AbhaPublication.root_report_id, AbhaPublication.published_at)
                 .where(~exists().where(listed.report_id == AbhaPublication.root_report_id,
                                        listed.usage_type == UsageType.REPORT_PUBLISHED_TO_ABHA))
                 .order_by(AbhaPublication.seq).limit(limit))
    if lab_id is not None:
        published = published.where(AbhaPublication.lab_member_id == lab_id)
    result = await db.execute(_usage_insert(["lab_member_id", "usage_type", "order_id", "report_id", "occurred_at"],
                                            published))
    counts["REPORT_PUBLISHED_TO_ABHA"] = result.rowcount or 0
    return counts


async def sweep_lab_fully(db: AsyncSession, lab_id: uuid.UUID) -> None:
    """Sweep one lab until a batch writes nothing (statement issue: a lab with more unswept rows than one batch — the
    worker down for days — must not fail its reconciliation; data M-4)."""
    while inserted(await sweep_usage(db, lab_id=lab_id)):
        pass


def inserted(counts: dict[str, int]) -> int:
    return sum(counts[k] for k in SWEEP_KEYS if k != "accounts")


@dataclass
class Reconciliation:
    lab_id: uuid.UUID
    missing: list[uuid.UUID] = field(default_factory=list)   # completed (E-9) but not in the ledger's net set
    extra: list[uuid.UUID] = field(default_factory=list)     # in the ledger's net set but not completed (E-9)
    #: Review round 1 (K-8): completions ledgered in a month BEFORE the lab's billing start month and on no statement —
    #: never billed (usage before approval is free), but never "OK" either: ``billing-status`` lists them.
    unbilled: list[uuid.UUID] = field(default_factory=list)

    @property
    def issuable(self) -> bool:
        """The ledger matches the order history: statements may be issued (unbilled pre-start rows do not block)."""
        return not self.missing and not self.extra

    @property
    def ok(self) -> bool:
        return self.issuable and not self.unbilled


async def ledger_net_completions(db: AsyncSession, lab_id: uuid.UUID) -> set[uuid.UUID]:
    """The lab's ORDER_COMPLETED rows minus the reversed ones."""
    reversal = aliased(UsageEvent)
    rows = await db.execute(select(UsageEvent.order_id).where(
        UsageEvent.lab_member_id == lab_id, UsageEvent.usage_type == UsageType.ORDER_COMPLETED,
        ~exists().where(and_(reversal.reverses_id == UsageEvent.id))))
    return set(rows.scalars())


async def reconcile(db: AsyncSession, lab_id: uuid.UUID) -> Reconciliation:
    """The ledger against ``results.service.completed_orders`` (carry-forward: re-run at invoice time)."""
    expected = {row.order_id for row in await completed_orders(db, lab_id)}
    ledger = await ledger_net_completions(db, lab_id)
    return Reconciliation(lab_id, sorted(expected - ledger), sorted(ledger - expected),
                          await unbilled_before_start(db, lab_id))


async def unbilled_before_start(db: AsyncSession, lab_id: uuid.UUID) -> list[uuid.UUID]:
    """K-8: the orders of the lab's ORDER_COMPLETED rows in a month before its billing start month, on no statement."""
    from app.billing.models import StatementUsage
    rows = await db.execute(select(UsageEvent.order_id).join(
        LabBillingAccount, LabBillingAccount.lab_member_id == UsageEvent.lab_member_id).where(
        UsageEvent.lab_member_id == lab_id, UsageEvent.usage_type == UsageType.ORDER_COMPLETED,
        UsageEvent.billing_month < LabBillingAccount.billing_start_month,
        ~exists().where(StatementUsage.usage_event_id == UsageEvent.id)))
    return sorted(rows.scalars())


async def usage_rows_of_month(db: AsyncSession, lab_id: uuid.UUID, month: date) -> list[UsageEvent]:
    return list((await db.execute(select(UsageEvent).where(UsageEvent.lab_member_id == lab_id,
                                                           UsageEvent.billing_month == month)
                                  .order_by(UsageEvent.seq))).scalars())


async def usage_for(db: AsyncSession, lab_id: uuid.UUID, month: date, *, limit: int, offset: int
                    ) -> tuple[dict[UsageType, int], list[UsageEvent], int]:
    """The lab's ledger for one billing month: counts per type (every type, zero-filled), one page of rows, total."""
    counts = dict.fromkeys(UsageType, 0)
    for usage_type, n in (await db.execute(select(UsageEvent.usage_type, func.count()).where(
            UsageEvent.lab_member_id == lab_id, UsageEvent.billing_month == month).group_by(UsageEvent.usage_type))):
        counts[UsageType(usage_type)] = n
    rows = list((await db.execute(select(UsageEvent).where(UsageEvent.lab_member_id == lab_id,
                                                           UsageEvent.billing_month == month)
                                  .order_by(UsageEvent.seq).limit(limit).offset(offset))).scalars())
    return counts, rows, sum(counts.values())
