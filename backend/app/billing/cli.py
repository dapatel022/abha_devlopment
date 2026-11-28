"""Operator commands for billing (plan 07), registered by ``app/cli.py`` (ledger ruling R7-4).

    python -m app.cli load-price-list --file F --actor A [--dry-run]   a price-list version from a JSON file
    python -m app.cli billing-issue-statements --through YYYY-MM --actor A [--lab ID] [--allow-open-month]
                                               [--order-fee-zero]
                                                        issue monthly statements (one line per lab-month); with
                                                        --order-fee-zero (and --lab) the per-order fee of a price list
                                                        that is no longer allowed is billed at ₹0 (audited)
    python -m app.cli dhis-report --month YYYY-MM       the DHIS incentive counts (never an ABHA digest)
    python -m app.cli billing-sweep                     turn order history into usage-ledger rows now (counts)
    python -m app.cli billing-status                    price list in force, ledger rows this India month, labs whose
                                                        ledger does not reconcile, or that have completions before
                                                        their billing start month (ids and counts only)

Ids, months, codes and paise only — never a name, GSTIN, payment reference or ABHA digest.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys

from app.db import SessionLocal, dispose_engines
from app.errors import ApiError

_ACTOR = re.compile(r"[A-Za-z0-9._:/-]{1,128}")


async def _run(coro):
    try:
        return await coro
    finally:
        await dispose_engines()


def add_parsers(sub) -> None:
    load = sub.add_parser("load-price-list", help="load a billing price-list version from a JSON file (idempotent)")
    load.add_argument("--file", required=True)
    load.add_argument("--actor", required=True, help="opaque id of the person loading it, e.g. ops:asha")
    load.add_argument("--dry-run", action="store_true", help="check and print, change nothing")
    issue = sub.add_parser("billing-issue-statements", help="issue monthly statements up to a month (one line each)")
    issue.add_argument("--through", required=True, help="YYYY-MM: the last month to issue")
    issue.add_argument("--actor", required=True, help="opaque id of the person issuing, e.g. ops:asha")
    issue.add_argument("--lab", default=None, help="one lab's member id (default: every lab with an account)")
    issue.add_argument("--allow-open-month", action="store_true", help="local/test only: issue the current month")
    issue.add_argument("--order-fee-zero", action="store_true",
                       help="with --lab: bill a per-order fee the deployment no longer allows at ₹0 (audited)")
    report = sub.add_parser("dhis-report", help="the DHIS incentive counts for a month (counts and amounts only)")
    report.add_argument("--month", required=True, help="YYYY-MM")
    sub.add_parser("billing-sweep", help="write usage-ledger rows from order history now (counts only)")
    sub.add_parser("billing-status", help="price list in force, ledger rows this India month, unreconciled labs (ids)")


COMMANDS = frozenset({"load-price-list", "billing-sweep", "billing-status", "billing-issue-statements", "dhis-report"})


async def _dhis(month: str):
    from app.billing import dhis
    from app.billing.money import parse_month
    async with SessionLocal() as session:
        return await dhis.dhis_report(session, parse_month(month))


async def _issue(through: str, actor: str, lab: str | None, allow_open_month: bool, order_fee_zero: bool = False
                 ) -> list:
    import uuid

    from app.audit.service import Actor
    from app.billing import statements
    from app.billing.money import parse_month
    return await statements.issue_through(SessionLocal, through=parse_month(through), caller_or_actor=Actor("CLI", actor),
                                          lab_id=uuid.UUID(lab) if lab else None, allow_open_month=allow_open_month,
                                          order_fee_zero=order_fee_zero)


async def _sweep() -> dict[str, int]:
    from app.billing import usage
    totals = dict.fromkeys(usage.SWEEP_KEYS, 0)
    while True:
        async with SessionLocal() as session, session.begin():
            counts = await usage.sweep_usage(session)
        for key, n in counts.items():
            totals[key] += n
        if usage.inserted(counts) == 0:
            return totals


async def _status() -> tuple[int | None, str, dict[str, int], list, list]:
    from sqlalchemy import func, select

    from app.billing import dues, plans, prices, usage
    from app.billing.models import LabBillingAccount, UsageEvent, UsageType
    from app.billing.money import format_month
    async with SessionLocal() as session:
        month = await plans.current_month(session)
        in_force = await prices.price_list_for(session, month)
        counts = dict.fromkeys((t.value for t in UsageType), 0)
        for usage_type, n in await session.execute(select(UsageEvent.usage_type, func.count()).where(
                UsageEvent.billing_month == month).group_by(UsageEvent.usage_type)):
            counts[UsageType(usage_type).value] = n
        unreconciled, holds = [], []
        today = await plans.india_today(session)
        for lab_id in (await session.execute(select(LabBillingAccount.lab_member_id)
                                             .order_by(LabBillingAccount.lab_member_id))).scalars():
            check = await usage.reconcile(session, lab_id)
            if not check.ok:
                unreconciled.append((lab_id, len(check.missing), len(check.extra), len(check.unbilled)))
            held, until = await dues.tds_held(session, lab_id, today)       # review round 3 (N-3): holds are visible
            if held:
                holds.append((lab_id, held, until))
        return (in_force.version if in_force else None), format_month(month), counts, unreconciled, holds


async def _load_price_list(path: str, actor: str, dry_run: bool) -> tuple[int, bool]:
    from pathlib import Path

    from app.billing import prices
    data = prices.PriceListIn(**json.loads(Path(path).read_text(encoding="utf-8")))  # noqa: ASYNC240 — a small local file
    async with SessionLocal() as session:
        row, created = await prices.load_price_list(session, data, actor_type="CLI", actor=actor)
        version = row.version
        if dry_run:
            await session.rollback()
        else:
            await session.commit()
        return version, created


def handle(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    if getattr(args, "actor", None) is not None and not _ACTOR.fullmatch(args.actor):
        parser.error("--actor must be 1-128 characters of A-Z a-z 0-9 . _ : / -")
    try:
        if args.command == "load-price-list":
            from pydantic import ValidationError
            try:
                version, created = asyncio.run(_run(_load_price_list(args.file, args.actor, args.dry_run)))
            except (ValidationError, ValueError, OSError):
                print("error: PRICE_LIST_INVALID (the file is not a valid price list)", file=sys.stderr)
                return 2
            suffix = " — dry run, nothing changed" if args.dry_run else ""
            print(f"version {version} ({'created' if created else 'unchanged'}){suffix}")
            return 0
        if args.command == "billing-issue-statements":
            if args.lab is not None:
                try:
                    __import__("uuid").UUID(args.lab)
                except ValueError:
                    parser.error("--lab must be a member id (UUID)")
            failed = False
            if args.order_fee_zero and args.lab is None:
                parser.error("--order-fee-zero needs --lab")
            for r in asyncio.run(_run(_issue(args.through, args.actor, args.lab, args.allow_open_month,
                                             args.order_fee_zero))):
                state = (f"error {r.error}" if r.error else f"skipped {r.skipped}" if r.skipped
                         else "already_issued" if r.already_issued else "issued")
                failed = failed or r.error is not None
                print(f"{r.lab_id}\t{r.month:%Y-%m}\t{state}\t{r.statement_id or '-'}\tcredit_notes "
                      f"{len(r.credit_note_ids)}")
            return 1 if failed else 0
        if args.command == "dhis-report":
            r = asyncio.run(_run(_dhis(args.month)))
            def paise(v):
                return "null" if v is None else str(v)
            print(f"month\t{r.month:%Y-%m}\nscheme_active\t{str(r.scheme_active).lower()}\tnote\t{r.note or '-'}")
            for line in r.labs:
                print(f"lab {line.lab_id}\thfr {line.hfr_id or '-'}\tpublished {line.published}\tcounted "
                      f"{line.counted}\teligible {str(line.eligible).lower()}\tamount_paise {paise(line.amount_paise)}")
            print(f"network_counted\t{r.network_counted}\nnetwork_facilities\t{r.network_facilities}\n"
                  f"network_eligible\t{str(r.network_eligible).lower()}\nnetwork_amount_paise\t"
                  f"{paise(r.network_amount_paise)}\nnetwork_conditions\t{','.join(r.network_conditions)}\n"
                  f"rate_category\t{r.rate_category}\npast_claim_window\t{str(r.past_claim_window).lower()}")
            return 0
        if args.command == "billing-sweep":
            totals = asyncio.run(_run(_sweep()))
            for key, n in totals.items():
                print(f"{key}\t{n}")
            return 0
        if args.command == "billing-status":
            version, month, counts, unreconciled, holds = asyncio.run(_run(_status()))
            print(f"price_list_in_force\t{version if version is not None else 'none'}")
            print(f"month\t{month}")
            for key, n in counts.items():
                print(f"{key}\t{n}")
            print(f"unreconciled_labs\t{len(unreconciled)}")
            for lab_id, missing, extra, unbilled in unreconciled:
                print(f"{lab_id}\tmissing {missing}\textra {extra}\tunbilled_before_start {unbilled}")
            print(f"tds_holds\t{len(holds)}")
            for lab_id, held, until in holds:
                print(f"{lab_id}\ttds_held_paise {held}\tuntil {until:%Y-%m-%d}")
            return 0
    except ApiError as exc:
        print(f"error: {exc.code}", file=sys.stderr)
        return 2
    return 1
