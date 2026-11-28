"""Operator commands for billing (plan 07), registered by ``app/cli.py`` (ledger ruling R7-4).

    python -m app.cli load-price-list --file F --actor A [--dry-run]   a price-list version from a JSON file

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


COMMANDS = frozenset({"load-price-list"})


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
    except ApiError as exc:
        print(f"error: {exc.code}", file=sys.stderr)
        return 2
    return 1
