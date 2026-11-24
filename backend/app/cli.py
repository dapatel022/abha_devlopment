"""Operator command line.

    python -m app.cli create-operator-key --name NAME   prints a new operator key ONCE
    python -m app.cli outbox-status                     events per status (FAILED needs attention)
    python -m app.cli outbox-requeue [--event-type T]   put FAILED events back in the queue

The raw key is not stored and cannot be recovered; store it in a password manager straight away.
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys

import app.models_registry  # noqa: F401 — every model mapped before use
from app.audit.service import AuditPolicyError, AuditService, assert_no_identifier
from app.auth.models import ApiKey, KeyRole, generate_api_key
from app.db import SessionLocal, dispose_engines
from app.outbox.service import outbox_counts, requeue_failed

_ACTOR = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")


async def _create_operator_key(name: str, actor: str) -> str:
    raw, prefix, digest = generate_api_key()
    async with SessionLocal() as session:
        key = ApiKey(role=KeyRole.OPERATOR, member_id=None, name=name, key_prefix=prefix, key_hash=digest)
        session.add(key)
        await session.flush()
        await AuditService(session).record(
            actor_key_id=None, actor_type="CLI", actor_user_id=actor, action="api_key.created",
            subject_type="api_key", subject_id=str(key.id),
            detail={"key_id": str(key.id), "key_prefix": prefix, "role": "OPERATOR"},
        )
        await session.commit()
    return raw


async def _outbox_status() -> dict[str, int]:
    async with SessionLocal() as session:
        return await outbox_counts(session)


async def _outbox_requeue(event_type: str | None, actor: str) -> int:
    async with SessionLocal() as session:
        count = await requeue_failed(session, event_type)
        if count:
            await AuditService(session).record(
                actor_key_id=None, actor_type="CLI", actor_user_id=actor, action="outbox.requeued",
                subject_type="outbox", subject_id=event_type or "all", detail={"count": count},
            )
        await session.commit()
        return count


async def _run(coro):
    try:
        return await coro
    finally:
        await dispose_engines()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create-operator-key", help="issue a new operator API key")
    create.add_argument("--name", required=True, help="what this key is for (no personal data)")
    create.add_argument("--actor", required=True,
                        help="opaque id of the person issuing it, e.g. ops:asha (recorded in the audit trail)")
    sub.add_parser("outbox-status", help="count outbox events per status")
    requeue = sub.add_parser("outbox-requeue", help="put FAILED outbox events back in the queue")
    requeue.add_argument("--event-type", default=None)
    requeue.add_argument("--actor", required=True, help="opaque id of the person requeueing, e.g. ops:asha")
    args = parser.parse_args(argv)

    if args.command == "create-operator-key":
        name = args.name.strip()
        if not 1 <= len(name) <= 100:
            parser.error("--name must be 1-100 characters")
        if not _ACTOR.match(args.actor):
            parser.error("--actor must be 1-128 characters of A-Z a-z 0-9 . _ : / -")
        try:
            assert_no_identifier(name, "--name", caller_supplied=True)
            assert_no_identifier(args.actor, "--actor", caller_supplied=True)
        except AuditPolicyError:
            parser.error("--name/--actor must not contain a health identifier, phone number or email")
        raw = asyncio.run(_run(_create_operator_key(name, args.actor)))
        print("Operator key (shown once, store it now):", file=sys.stderr)
        print(raw)
        return 0
    if args.command == "outbox-status":
        for status, count in asyncio.run(_run(_outbox_status())).items():
            print(f"{status}\t{count}")
        return 0
    if args.command == "outbox-requeue":
        if not _ACTOR.match(args.actor):
            parser.error("--actor must be 1-128 characters of A-Z a-z 0-9 . _ : / -")
        print(f"requeued\t{asyncio.run(_run(_outbox_requeue(args.event_type, args.actor)))}")
        return 0
    return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:  # never print a traceback (messages can carry values)
        from app.errors import describe_exception
        print(f"error: {describe_exception(exc)}", file=sys.stderr)
        raise SystemExit(1) from None
