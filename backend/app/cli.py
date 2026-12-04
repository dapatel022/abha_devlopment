"""Operator command line.

    python -m app.cli create-operator-key --name NAME   prints a new operator key ONCE
    python -m app.cli outbox-status                     events per status (FAILED needs attention)
    python -m app.cli outbox-requeue [--event-type T]   put FAILED events back in the queue
    python -m app.cli create-operator-user --full-name N --phone P --actor A
                                                        a person who signs in to the operator dashboard
    python -m app.cli deactivate-operator-user --user-id U --actor A
                                                        end that operator person (memberships, sessions; audited)
    python -m app.cli messages-list [--to PHONE|EMAIL] [--limit N]   the local capture inbox (masks only)
    python -m app.cli messages-show ID                  one captured message's text (local/test only)
    python -m app.cli clear-unreadable-holds (--id ID ... | --key-fingerprint FP) --actor A
                                                        OWNER credentials: later summary sweeps retry those rows
    python -m app.cli rotate-pii-keys [--dry-run|--verify] [--batch-size N]
                                                        convert protected values to the current PII keys
                                                        (procedure: app/security/rotation.py)
    python -m app.cli load-catalogue --actor A          load/correct the versioned test catalogue seed (idempotent)
    python -m app.cli load-pincodes --actor A [--csv F [--replace-all [--force]]] [--dry-run]
                                                        pincode centroids from the India Post directory CSV
                                                        (default: the committed seed; never withdraws without
                                                        --replace-all)
    python -m app.cli load-price-list --file F --actor A [--dry-run]   plan 07 billing commands: app/billing/cli.py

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


async def _order_timer_status() -> list:
    from app.orders.timers import poisoned_orders
    async with SessionLocal() as session:
        return await poisoned_orders(session)


async def _critical_alert_status() -> tuple[list, list]:
    from app.results.critical import needing_operator
    async with SessionLocal() as session:
        return await needing_operator(session)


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


async def _create_operator_user(full_name: str, phone: str, actor: str) -> str:
    from app.audit.service import Actor
    from app.people import service

    async with SessionLocal() as session:
        who = Actor("CLI", actor)
        user, _ = await service.ensure_user(session, who, full_name=full_name, phone=phone)
        # Not active until that person signs in by phone OTP: the CLI proved nothing about the phone.
        await service.add_membership(session, who, user, None, "OPERATOR", active=False)
        await session.commit()
        return user.phone_mask


async def _messages_list(to: str | None, limit: int) -> list[tuple]:
    from sqlalchemy import select

    from app.messaging.models import OutgoingMessage
    from app.security import contacts

    query = select(OutgoingMessage).order_by(OutgoingMessage.created_at.desc()).limit(limit)
    if to:
        digests = contacts.email_digests(contacts.normalise_email(to)) if "@" in to \
            else contacts.phone_digests(contacts.normalise_phone(to))
        query = query.where(OutgoingMessage.destination_digest.in_(digests))
    async with SessionLocal() as session:
        return [(m.id, m.created_at.isoformat(), m.template.value, m.channel.value, m.destination_mask, m.status.value)
                for m in (await session.execute(query)).scalars()]


async def _message_text(message_id: str) -> str | None:
    import uuid

    from app.messaging.models import OutgoingMessage

    async with SessionLocal() as session:
        message = await session.get(OutgoingMessage, uuid.UUID(message_id))
        return message.body_text() if message else None


async def _load_catalogue(actor: str) -> dict:
    from app.audit.service import Actor
    from app.catalogue.seed import load_catalogue
    async with SessionLocal() as session:
        result = await load_catalogue(session, Actor("CLI", actor))
        await session.commit()
        return result


async def _load_pincodes(actor: str, csv_path: str | None, replace_all: bool, force: bool, dry_run: bool) -> dict:
    from app.audit.service import Actor
    from app.catalogue import geo
    rows = geo.read_offices_csv(csv_path or geo.SEED_OFFICES_CSV)
    async with SessionLocal() as session:
        # The built-in seed is create-only: it never moves or reinstates a pincode a fuller load placed (round 3).
        result = await geo.load_pincodes(session, Actor("CLI", actor), rows, source="DOP", replace_all=replace_all,
                                         force=force, dry_run=dry_run, create_only=csv_path is None)
        # The counts — including how many pincodes would be withdrawn — are printed BEFORE anything is committed.
        print("pincode centroids{}: created {created}, updated {updated}, unchanged {unchanged}, reinstated "
              "{reinstated}, withdrawn {withdrawn}".format(" (dry run, nothing changed)" if dry_run else "", **result))
        if dry_run:
            await session.rollback()
        else:
            await session.commit()
        return result


async def _storage_check() -> list[tuple[str, str]]:
    """Plan 04B: the report storage is reachable, holds ciphertext, and is private. Names and verdicts only."""
    import uuid

    import httpx

    from app.config import get_settings
    from app.storage import envelope, s3
    probe = b"%PDF-1.7\nstorage-check\n%%EOF\n"
    file_id = uuid.uuid4()
    stored = await envelope.store(file_id, probe)
    raw = await s3.client().get(stored.object_key)
    back = b"".join([c async for c in envelope.open_stream(file_id, stored.object_key, stored.wrapped_key)])
    s = get_settings()
    async with httpx.AsyncClient(timeout=10) as http:
        anonymous = (await http.get(f"{s.STORAGE_ENDPOINT_URL}/{s.STORAGE_BUCKET}/{stored.object_key}")).status_code
    listing = (await s3.client().probe("GET", f"/{s.STORAGE_BUCKET}"))[0]
    return [("round_trip", "ok" if back == probe else "FAILED"),
            ("stored_bytes_are_ciphertext", "no" if raw.startswith(b"%PDF") or b"storage-check" in raw else "yes"),
            ("anonymous_read", "refused" if anonymous == 403 else f"ALLOWED ({anonymous})"),
            ("bucket_listing", "refused" if listing == 403 else f"ALLOWED ({listing})")]


async def _report_object_check(file_id: str) -> list[tuple[str, str]] | None:
    """Plan 04B: one report file's object as stored — it must not be the PDF, and must decrypt to it."""
    import hashlib
    import uuid

    from sqlalchemy import select

    from app.db import SessionLocal
    from app.results.models import ReportFile
    from app.storage import envelope, s3
    async with SessionLocal() as session:
        row = (await session.execute(select(ReportFile.object_key, ReportFile.data_key_encrypted, ReportFile.sha256)
                                     .where(ReportFile.id == uuid.UUID(file_id)))).first()
    if row is None:
        return None
    raw = await s3.client().get(row.object_key)
    plain = b"".join([c async for c in envelope.open_stream(uuid.UUID(file_id), row.object_key,
                                                            row.data_key_encrypted)])
    return [("object_starts_with_pdf", "yes" if raw.startswith(b"%PDF") else "no"),
            ("object_contains_pdf_text", "yes" if b"%%EOF" in raw or b"obj" in raw[:4096] else "no"),
            ("decrypts_to_the_uploaded_file", "yes" if hashlib.sha256(plain).hexdigest() == row.sha256 else "no")]


async def _phone_text_status() -> list:
    """Plan 05 (P5-19); plan WEB B6: ``app.messaging.status`` (one implementation with the operator's web route)."""
    from app.messaging import status
    async with SessionLocal() as session:
        return [(r["phone_digest"], r["sender_member_id"], r["clinic_member_id"], r["held_on"], r["held_count"],
                 r["state"]) for r in await status.phone_text_status(session)]


async def _self_link_counts() -> list:
    """Web review round 2 (Z-13 (c)): ``app.messaging.status`` (one implementation with the operator's web route)."""
    from app.messaging import status
    async with SessionLocal() as session:
        rows = [(r["sender_member_id"], r["india_day"], r["self_links"], r["clinic_member_id"], r["found"])
                for r in await status.self_link_counts(session)]
        # Web review round 3 (AA-8): FIND per lab, and phones swept across senders (mask only).
        labs = [(r["lab_member_id"], r["india_day"], r["found"]) for r in await status.self_link_lab_counts(session)]
        phones = [(r["phone_mask"], r["india_day"], r["self_links"], r["senders"])
                  for r in await status.self_link_phone_counts(session)]
        return [rows, labs, phones]


async def _unreadable_hold_count() -> int:
    from app.messaging import status
    async with SessionLocal() as session:
        return await status.unreadable_hold_count(session)


async def _key_not_loaded_hold_count() -> int:
    from app.messaging import status
    async with SessionLocal() as session:
        return await status.key_not_loaded_hold_count(session)


def _owner_engine_for_service_database():
    """The OWNER role's engine (``MIGRATION_DATABASE_URL``), refused when it names another database than the service's."""
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.config import get_settings
    from app.migration_guard import migration_setting
    owner_url = migration_setting("MIGRATION_DATABASE_URL")
    if not owner_url:
        raise SystemExit("MIGRATION_DATABASE_URL (the owner role) is needed for this command")
    owner, service = make_url(owner_url), make_url(get_settings().DATABASE_URL)
    if (owner.host, owner.port, owner.database) != (service.host, service.port, service.database):
        raise SystemExit("MIGRATION_DATABASE_URL and DATABASE_URL name different databases; refusing")
    return create_async_engine(owner_url, hide_parameters=True)


async def _clear_unreadable_holds(*, ids: list[str] | None, fingerprint: str | None, actor: str) -> int:
    """Review round 3 (J-8, DONT-DO #41 — the way back): clear the unreadable stamp (and the failed-attempt count) of the
    chosen held-text rows, or of every stamped row on one encryption-key fingerprint, with the OWNER credentials — the
    database lets only the owner clear a stamp. Audited in the same transaction. Later sweeps try the rows again."""
    import uuid as _uuid

    from sqlalchemy import update
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.messaging.models import PhoneTextHold
    if (ids is None) == (fingerprint is None):
        raise SystemExit("give --id (one or more) or --key-fingerprint, not both")
    where = [PhoneTextHold.unreadable_at.is_not(None)]
    where.append(PhoneTextHold.id.in_([_uuid.UUID(i) for i in ids]) if ids is not None
                 else PhoneTextHold.enc_key_fp == fingerprint)
    engine = _owner_engine_for_service_database()
    try:
        async with AsyncSession(engine) as session, session.begin():
            cleared = len((await session.execute(update(PhoneTextHold).where(*where).values(
                unreadable_at=None, summary_attempts=0).returning(PhoneTextHold.id))).all())
            await AuditService(session).record(
                actor_key_id=None, actor_type="CLI", actor_user_id=actor, action="held_texts.unreadable_cleared",
                subject_type="phone_text_holds", subject_id="phone_text_holds",
                detail={"count": cleared, "selected_by": "ids" if ids is not None else "key_fingerprint"})
    finally:
        await engine.dispose()
    return cleared


async def _register_key_fingerprints() -> list[tuple[str, str, str]]:
    """Review round 2 (security M-1): register the CURRENT (and any PREVIOUS) PII keys' fingerprints with the OWNER
    role (``MIGRATION_DATABASE_URL``, environment or ``backend/alembic/.env``) — the database accepts a rotated
    held-text row or sent text only to a registered fingerprint, and the service role cannot register one. Refused when
    the owner URL points at another database than the service's. Returns (setting, kind, fingerprint) — never a key."""
    from sqlalchemy import text
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.config import get_settings
    from app.migration_guard import migration_setting
    from app.security import crypto
    s = get_settings()
    owner_url = migration_setting("MIGRATION_DATABASE_URL")
    if not owner_url:
        raise SystemExit("MIGRATION_DATABASE_URL (the owner role) is needed to register key fingerprints")
    owner, service = make_url(owner_url), make_url(s.DATABASE_URL)
    if (owner.host, owner.port, owner.database) != (service.host, service.port, service.database):
        raise SystemExit("MIGRATION_DATABASE_URL and DATABASE_URL name different databases; refusing to register")
    keys = [("PII_HMAC_KEY", "HMAC", s.PII_HMAC_KEY), ("PII_HMAC_KEY_PREVIOUS", "HMAC", s.PII_HMAC_KEY_PREVIOUS),
            ("PII_ENCRYPTION_KEY", "ENCRYPTION", s.PII_ENCRYPTION_KEY),
            ("PII_ENCRYPTION_KEY_PREVIOUS", "ENCRYPTION", s.PII_ENCRYPTION_KEY_PREVIOUS)]
    done = [(name, kind, crypto.key_fingerprint(key)) for name, kind, key in keys if key]
    engine = create_async_engine(owner_url, hide_parameters=True)
    try:
        async with engine.begin() as conn:
            for _name, kind, fp in done:
                await conn.execute(text("INSERT INTO key_fingerprints (fingerprint, key_kind) VALUES (:f, :k) "
                                        "ON CONFLICT DO NOTHING"), {"f": fp, "k": kind})
            # S-2: the CURRENT keys' fingerprints are the one current per kind (the previous ones are not) — a rotation
            # may only move a row TO them. Unset first: the unique index allows one current per kind at any moment.
            for name, kind, fp in done:
                if not name.endswith("_PREVIOUS"):
                    await conn.execute(text("UPDATE key_fingerprints SET is_current = false WHERE key_kind = :k "
                                            "AND is_current AND fingerprint <> :f"), {"f": fp, "k": kind})
                    await conn.execute(text("UPDATE key_fingerprints SET is_current = true WHERE fingerprint = :f "
                                            "AND key_kind = :k"), {"f": fp, "k": kind})
    finally:
        await engine.dispose()
    return done


async def _cancelled_order_status(days: int = 7) -> list:
    """Review round 1 (G-1); plan WEB B6: ``app.messaging.status`` (one implementation with the web route)."""
    from app.messaging import status
    async with SessionLocal() as session:
        return [(r["sender_member_id"], r["phone_digest"], r["cancelled"])
                for r in await status.cancelled_order_status(session, days)]


async def _deactivate_operator_user(user_id: str, actor: str) -> tuple[int, int]:
    """Plan WEB B6: end an operator PERSON — every OPERATOR membership revoked, every session of the person ended, the
    person deactivated when no other live membership remains; audited. Returns (memberships revoked, sessions ended).
    The e2e harness closes the operator login it made with this (a run may not leave one behind)."""
    import uuid as _uuid

    from sqlalchemy import func, select, update

    from app.people.models import Membership, User, UserRole, UserSession
    uid = _uuid.UUID(user_id)
    async with SessionLocal() as session, session.begin():
        user = (await session.execute(select(User).where(User.id == uid).with_for_update())).scalar_one_or_none()
        if user is None:
            raise SystemExit("no such user")
        revoked = len((await session.execute(update(Membership).where(
            Membership.user_id == uid, Membership.role == UserRole.OPERATOR, Membership.revoked_at.is_(None))
            .values(revoked_at=func.now()).returning(Membership.id))).all())
        if not revoked and not (await session.execute(select(Membership.id).where(
                Membership.user_id == uid, Membership.role == UserRole.OPERATOR))).first():
            raise SystemExit("this user is not an operator user")
        ended = len((await session.execute(update(UserSession).where(
            UserSession.user_id == uid, UserSession.revoked_at.is_(None)).values(revoked_at=func.now())
            .returning(UserSession.id))).all())
        others = (await session.execute(select(Membership.id).where(
            Membership.user_id == uid, Membership.revoked_at.is_(None)).limit(1))).first()
        if others is None:
            user.is_active = False
        await AuditService(session).record(
            actor_key_id=None, actor_type="CLI", actor_user_id=actor, action="operator_user.deactivated",
            subject_type="user", subject_id=str(uid),
            detail={"user_id": uid, "memberships_revoked": revoked, "sessions_ended": ended,
                    "deactivated": others is None})
    return revoked, ended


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
    sub.add_parser("order-timer-status", help="orders whose timers keep failing (ids only; retried hourly)")
    sub.add_parser("critical-alert-status", help="open critical results whose escalation reached nobody or keeps "
                   "failing (order ids only; phone the clinic)")
    requeue = sub.add_parser("outbox-requeue", help="put FAILED outbox events back in the queue")
    requeue.add_argument("--event-type", default=None)
    requeue.add_argument("--actor", required=True, help="opaque id of the person requeueing, e.g. ops:asha")
    deactivate = sub.add_parser("deactivate-operator-user", help="end an operator person: memberships revoked, "
                                "sessions ended (audited)")
    deactivate.add_argument("--user-id", required=True)
    deactivate.add_argument("--actor", required=True, help="opaque id of the person deactivating, e.g. ops:asha")
    op_user = sub.add_parser("create-operator-user", help="a person who signs in to the operator dashboard")
    op_user.add_argument("--full-name", required=True)
    op_user.add_argument("--phone", required=True, help="Indian mobile number; stored protected, never printed")
    op_user.add_argument("--actor", required=True, help="opaque id of the person creating it, e.g. ops:asha")
    listing = sub.add_parser("messages-list", help="captured messages, newest first (masks only)")
    listing.add_argument("--to", default=None, help="only messages to this phone number or email")
    listing.add_argument("--limit", type=int, default=20)
    show = sub.add_parser("messages-show", help="print one captured message's text (local/test only)")
    show.add_argument("message_id")
    sub.add_parser("register-key-fingerprints", help="register the current and previous PII keys' fingerprints (OWNER "
                   "credentials: MIGRATION_DATABASE_URL) — needed before rotate-pii-keys")
    rotate = sub.add_parser("rotate-pii-keys", help="convert protected phone/email values to the current keys")
    rotate.add_argument("--batch-size", type=int, default=500)
    rotate.add_argument("--dry-run", action="store_true",
                        help="read and decrypt one batch per table without writing (proves the previous key works)")
    rotate.add_argument("--verify", action="store_true",
                        help="count rows still on an older key; exits 1 while any remain")
    catalogue = sub.add_parser("load-catalogue", help="load or correct the test catalogue seed (idempotent)")
    catalogue.add_argument("--actor", required=True, help="opaque id of the person loading it, e.g. ops:asha")
    pins = sub.add_parser("load-pincodes", help="pincode centroids from the India Post directory (idempotent)")
    pins.add_argument("--actor", required=True, help="opaque id of the person loading it, e.g. ops:asha")
    pins.add_argument("--csv", default=None, help="the data.gov.in 'All India Pincode Directory' CSV (default: seed). "
                      "A normal load only adds, updates and reinstates pincodes; it never withdraws any")
    pins.add_argument("--replace-all", action="store_true",
                      help="also withdraw active pincodes missing from --csv (never from the seed); refused for an "
                           "empty result, or when it would withdraw more than 10%% of the active pincodes, unless --force")
    pins.add_argument("--force", action="store_true",
                      help="with --replace-all: accept withdrawing more than 10%% of the active pincodes")
    pins.add_argument("--dry-run", action="store_true", help="print the counts and change nothing")
    clear = sub.add_parser("clear-unreadable-holds", help="OWNER credentials: clear the unreadable stamp of held-text "
                           "rows so later summary sweeps try them again (audited)")
    clear.add_argument("--id", action="append", dest="ids", help="a held-text row id (repeatable)")
    clear.add_argument("--key-fingerprint", dest="fingerprint", help="every stamped row on this encryption key")
    clear.add_argument("--actor", required=True)
    sub.add_parser("phone-text-status", help="routine texts held by the per-(sender, phone) ceiling (phone digests "
                   "only; rows the summary sweep could not read are marked unreadable)")
    cancelled = sub.add_parser("cancelled-order-status", help="orders cancelled before any lab acted, per (sender, phone "
                               "digest) — shows an app spraying orders at a phone (ids and counts only)")
    cancelled.add_argument("--days", type=int, default=7)
    sub.add_parser("storage-check", help="report storage: reachable, ciphertext at rest, private (verdicts only)")
    obj = sub.add_parser("report-object-check", help="one report file as stored: not the PDF, decrypts to it")
    obj.add_argument("file_id")
    from app.billing import cli as billing_cli
    billing_cli.add_parsers(sub)   # plan 07 (ledger ruling R7-4)
    from app.abdm import cli as abdm_cli
    abdm_cli.add_parsers(sub)      # plan 06
    args = parser.parse_args(argv)
    if args.command in billing_cli.COMMANDS:
        return billing_cli.handle(args, parser)
    if args.command in abdm_cli.COMMANDS:
        return abdm_cli.handle(args, parser)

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
    if args.command == "deactivate-operator-user":
        import uuid as _uuid
        if not _ACTOR.match(args.actor):
            parser.error("--actor must be 1-128 characters of A-Z a-z 0-9 . _ : / -")
        try:
            _uuid.UUID(args.user_id)
        except ValueError:
            parser.error("--user-id must be a UUID")
        revoked, ended = asyncio.run(_run(_deactivate_operator_user(args.user_id, args.actor)))
        print(f"memberships_revoked\t{revoked}")
        print(f"sessions_ended\t{ended}")
        return 0
    if args.command == "create-operator-user":
        from app.security import contacts
        name = args.full_name.strip()
        if not _ACTOR.match(args.actor) or not 2 <= len(name) <= 120:
            parser.error("--actor must be 1-128 characters of A-Z a-z 0-9 . _ : / -; --full-name 2-120 characters")
        try:
            phone = contacts.normalise_phone(args.phone)
            assert_no_identifier(name, "--full-name", caller_supplied=True)
        except (ValueError, AuditPolicyError):
            parser.error("--phone must be an Indian mobile number and --full-name must not contain one")
        print(f"operator user created; signs in with the phone ending {asyncio.run(_run(_create_operator_user(name, phone, args.actor)))}")
        return 0
    if args.command in ("messages-list", "messages-show"):
        from app.config import get_settings
        if get_settings().ENVIRONMENT not in ("local", "test"):
            parser.error("the capture inbox is only readable in ENVIRONMENT=local/test")
        if args.command == "messages-list":
            for row in asyncio.run(_run(_messages_list(args.to, args.limit))):
                print("\t".join(str(v) for v in row))
            return 0
        body = asyncio.run(_run(_message_text(args.message_id)))
        if body is None:
            print("no such message", file=sys.stderr)
            return 1
        print(body)
        return 0
    if args.command == "register-key-fingerprints":
        for name, kind, fp in asyncio.run(_run(_register_key_fingerprints())):
            print(f"registered {kind} key fingerprint {fp} ({name}{'' if name.endswith('_PREVIOUS') else ', current'})")
        return 0
    if args.command == "rotate-pii-keys":
        from app.security import rotation
        hmac_fp, enc_fp = rotation.target_fingerprints()
        print(f"target keys: hmac={hmac_fp} enc={enc_fp}")
        if args.verify:
            counts = asyncio.run(_run(rotation.remaining()))
            for table, n in counts.items():
                print(f"  {table}: {n} row(s) still on an older key")
            for table, n in asyncio.run(_run(rotation.skipped())).items():
                print(f"  {table}: {n} unreadable row(s) skipped (stamped by the summary sweep; never converted)")
            return 0 if sum(counts.values()) == 0 else 1
        try:
            counts = asyncio.run(_run(rotation.rotate(args.batch_size, args.dry_run)))
        except rotation.RotationError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        for table, n in counts.items():
            print(f"  {table}: {n} row(s) {'read' if args.dry_run else 'converted'}")
        for table, n in asyncio.run(_run(rotation.skipped())).items():
            if n:
                print(f"  {table}: {n} unreadable row(s) skipped (stamped by the summary sweep; never converted)")
        if args.dry_run:
            print("dry run OK: the previous key reads at least one batch of every table. This is NOT a count "
                  "of the work remaining; use --verify for that.")
        return 0
    if args.command == "load-catalogue":
        if not _ACTOR.match(args.actor):
            parser.error("--actor must be 1-128 characters of A-Z a-z 0-9 . _ : / -")
        result = asyncio.run(_run(_load_catalogue(args.actor)))
        print("catalogue seed v{seed_version}: created {created}, updated {updated}, unchanged {unchanged}".format(
            **result))
        return 0
    if args.command == "load-pincodes":
        if not _ACTOR.match(args.actor):
            parser.error("--actor must be 1-128 characters of A-Z a-z 0-9 . _ : / -")
        if args.replace_all and not args.csv:
            parser.error("--replace-all needs --csv: the built-in seed never withdraws pincodes")
        if args.force and not args.replace_all:
            parser.error("--force only applies to --replace-all")
        from app.catalogue import geo
        try:
            asyncio.run(_run(_load_pincodes(args.actor, args.csv, args.replace_all, args.force, args.dry_run)))
        except (geo.PincodeFileError, geo.PincodeLoadError) as exc:
            print(f"error: {exc}", file=sys.stderr)  # names columns and counts only, never file values
            return 1
        return 0
    if args.command == "outbox-status":
        for status, count in asyncio.run(_run(_outbox_status())).items():
            print(f"{status}\t{count}")
        return 0
    if args.command == "order-timer-status":
        ids = asyncio.run(_run(_order_timer_status()))
        print(f"poisoned\t{len(ids)}")
        for order_id in ids:
            print(order_id)
        return 0
    if args.command == "critical-alert-status":
        unreached, failing = asyncio.run(_run(_critical_alert_status()))
        print(f"unreached\t{len(unreached)}")
        for order_id in unreached:
            print(order_id)
        print(f"failing\t{len(failing)}")
        for order_id in failing:
            print(order_id)
        return 0
    if args.command == "clear-unreadable-holds":
        if not _ACTOR.match(args.actor):
            parser.error("--actor must be 1-128 characters of A-Z a-z 0-9 . _ : / -")
        if args.fingerprint is not None and not re.fullmatch(r"[0-9a-f]{16}", args.fingerprint):
            parser.error("--key-fingerprint is 16 lowercase hex characters (as phone-text-status shows it)")
        try:
            for row_id in args.ids or []:
                __import__("uuid").UUID(row_id)
        except ValueError:
            parser.error("--id must be a UUID")
        print(f"cleared\t{asyncio.run(_run(_clear_unreadable_holds(ids=args.ids, fingerprint=args.fingerprint, actor=args.actor)))}")
        return 0
    if args.command == "phone-text-status":
        print(f"unreadable\t{asyncio.run(_run(_unreadable_hold_count()))}")      # round 2 (data I-2): first, always
        print(f"key_not_available\t{asyncio.run(_run(_key_not_loaded_hold_count()))}")   # round 3 (J-8): retried
        rows = asyncio.run(_run(_phone_text_status()))
        print(f"rows\t{len(rows)}")
        for digest, sender, clinic, held_on, held, state in rows:
            print(f"{digest[:12]}\tsender {sender}\tclinic {clinic}\t{held_on}\theld {held}\t{state}")
        links, labs, phones = asyncio.run(_run(_self_link_counts()))       # web review round 2 (Z-13 (c))
        print(f"self_link_rows\t{len(links)}")
        for sender, day, n, clinic, found in links:
            print(f"self links\tsender {sender}\t{day}\t{n}\tclinic {clinic}\tthrough find {found}")
        for lab, day, found in labs:                                        # web review round 3 (AA-8)
            print(f"self links through find\tlab {lab}\t{day}\t{found}")
        for mask, day, n, senders in phones:
            print(f"self links on one phone\t{mask}\t{day}\t{n}\tsenders {senders}")
        return 0
    if args.command == "cancelled-order-status":
        if not 1 <= args.days <= 90:
            parser.error("--days must be 1-90")
        rows = asyncio.run(_run(_cancelled_order_status(args.days)))
        print(f"senders_and_phones\t{len(rows)}")
        for sender, digest, cancelled_count in rows:
            print(f"sender {sender}\t{digest[:12]}\tcancelled before any lab acted {cancelled_count}")
        return 0
    if args.command == "storage-check":
        lines = asyncio.run(_run(_storage_check()))
        for name, verdict in lines:
            print(f"{name}\t{verdict}")
        return 0 if all(v in ("ok", "yes", "refused") for _n, v in lines) else 1
    if args.command == "report-object-check":
        import uuid as _uuid
        try:
            _uuid.UUID(args.file_id)
        except ValueError:
            parser.error("file_id must be a UUID")
        lines = asyncio.run(_run(_report_object_check(args.file_id)))
        if lines is None:
            print("error: no such report file", file=sys.stderr)
            return 1
        for name, verdict in lines:
            print(f"{name}\t{verdict}")
        return 0 if [v for _n, v in lines] == ["no", "no", "yes"] else 1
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
