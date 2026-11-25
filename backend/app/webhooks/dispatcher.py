"""The webhook dispatcher — runs inside the worker process (``app.outbox.worker.main``).

★ PER-DESTINATION ISOLATION (carry-forward). Claims are serialised by an advisory lock and never take a delivery for a
  member that already has one in flight (``leased_until`` in the future). Up to ``WEBHOOK_CONCURRENCY`` deliveries run at
  once, each as its own task; a new claim is made whenever a slot frees up — so one slow member occupies ONE slot and
  everyone else keeps flowing. Ordering between events is NOT guaranteed (``seq`` lets receivers order them).
★ READ → CALL → WRITE. No database transaction is open during the HTTP call (a 10-second receiver must not hold a
  connection or a lock). The outcome is written with a fencing check on ``attempts``.
★ SSRF AT DELIVERY (carry-forward, DONT-DO #26/#29). The approved URL's host is IDNA-normalised and RESOLVED now; if ANY
  address is private, loopback, link-local (incl. 169.254.169.254), CGNAT, multicast, reserved, unspecified or an
  IPv4-embedding IPv6 form, the attempt is refused (``PRIVATE_ADDRESS``). The connection goes to the checked address
  (pinned: no second lookup, so DNS cannot change between check and connect), with the original Host header and TLS
  name. Redirects are never followed. Plain http only to 127.0.0.1/localhost and only in local/test (the live check's
  receiver), exactly as plan 02's URL rule.
★ LOGS: delivery id, member id, attempt, status code or error CLASS, duration. Never the URL, never a body.
★ ROUND 1 (C2, a receiver that trickles its answer): ONE deadline covers DNS + connect + the whole exchange and is
  always shorter than the lease, so a lease can never lapse while its attempt still runs; this process never claims a
  delivery or a member it already has in flight (whatever the lease says); after a failed attempt the member's other
  deliveries pause too (per-destination backoff), so a bad endpoint costs one slot per pause, not a stream of slots;
  on stop, deliveries in flight get ``WEBHOOK_STOP_GRACE_SECONDS`` and are then cancelled (their lease expires and
  they are retried).
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import socket
import time
import uuid
from urllib.parse import urlsplit, urlunsplit

import httpx
from sqlalchemy import func, select, text, update

from app.config import get_settings
from app.db import SessionLocal
from app.errors import describe_exception
from app.members.models import Member
from app.outbox.worker import retry_delay
from app.security import crypto
from app.webhooks import service
from app.webhooks.models import DeliveryStatus, WebhookDelivery

logger = logging.getLogger("app.webhooks")

CLAIM_LOCK = 0x4F4E5748  # "ONWH"
LEASE_SECONDS = 60  # > WEBHOOK_TIMEOUT_SECONDS: an attempt that crashes is retried after this


class Refused(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


async def _getaddrinfo(host: str, port: int):
    return await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)


def _blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    from app.members.profile import _EMBEDDING_V6
    if ip.version == 6 and (ip.ipv4_mapped is not None or any(ip in net for net in _EMBEDDING_V6)):
        return True
    return not ip.is_global or ip.is_multicast or ip.is_unspecified or ip.is_reserved


async def resolve_target(url: str) -> tuple[str, str, str | None]:
    """``(pinned URL, Host header, TLS server name)`` — or ``Refused``."""
    from app.members.profile import _normalised_host
    parts = urlsplit(url)
    if parts.username or parts.password or not parts.hostname:
        raise Refused("BAD_URL")
    host = _normalised_host(parts.hostname)
    if host is None:
        raise Refused("BAD_URL")
    local = get_settings().ENVIRONMENT in ("local", "test")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    if parts.scheme == "http":
        if not (local and host in ("localhost", "127.0.0.1")):
            raise Refused("NOT_HTTPS")
        return urlunsplit(("http", f"127.0.0.1:{port}", parts.path or "/", parts.query, "")), parts.netloc, None
    if parts.scheme != "https":
        raise Refused("NOT_HTTPS")
    try:
        infos = await _getaddrinfo(host, port)
    except OSError:
        raise Refused("DNS_FAILED") from None
    addresses = []
    for info in infos:
        try:
            addresses.append(ipaddress.ip_address(info[4][0].split("%", 1)[0]))
        except ValueError:
            raise Refused("PRIVATE_ADDRESS") from None
    if not addresses or any(_blocked(ip) for ip in addresses):
        raise Refused("PRIVATE_ADDRESS")
    ip = addresses[0]
    netloc = f"[{ip}]:{port}" if ip.version == 6 else f"{ip}:{port}"
    return urlunsplit(("https", netloc, parts.path or "/", parts.query, "")), parts.netloc, host


def deadline_seconds() -> float:
    """The whole attempt's budget: the configured timeout, always below the lease (round 1, C2)."""
    return max(0.1, min(get_settings().WEBHOOK_TIMEOUT_SECONDS, LEASE_SECONDS * 0.8))


async def claim(limit: int, busy_ids: frozenset = frozenset(),
                busy_members: frozenset = frozenset()) -> list[tuple[uuid.UUID, uuid.UUID, int]]:
    """Lease up to ``limit`` due deliveries, at most ONE per member, none for a member with one in flight (by lease in
    any process, or in ``busy_members`` here), never one of ``busy_ids``. Returns ``(id, member_id, attempts)``."""
    if limit <= 0:
        return []
    settings = get_settings()
    async with SessionLocal() as session, session.begin():
        await session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": CLAIM_LOCK})
        busy = select(WebhookDelivery.member_id).where(text("status = 'PENDING'"),
                                                       WebhookDelivery.leased_until > func.now())
        rows = (await session.execute(
            select(WebhookDelivery.id, WebhookDelivery.member_id, WebhookDelivery.attempts)
            .where(text("status = 'PENDING'"), WebhookDelivery.available_at <= func.now(),
                   WebhookDelivery.member_id.not_in(busy),
                   *([WebhookDelivery.id.not_in(busy_ids)] if busy_ids else []),
                   *([WebhookDelivery.member_id.not_in(busy_members)] if busy_members else []))
            .order_by(WebhookDelivery.available_at, WebhookDelivery.created_at, WebhookDelivery.seq)
            .limit(200).with_for_update(skip_locked=True))).all()
        picked, members = [], set()
        for row in rows:
            if row.member_id in members:
                continue
            members.add(row.member_id)
            if row.attempts >= settings.WEBHOOK_MAX_ATTEMPTS:  # crashes / lost leases used the budget up
                await session.execute(update(WebhookDelivery).where(WebhookDelivery.id == row.id).values(
                    status=DeliveryStatus.FAILED, last_error="ATTEMPTS_EXHAUSTED", leased_until=None))
                continue
            token = (await session.execute(
                update(WebhookDelivery).where(WebhookDelivery.id == row.id)
                .values(attempts=WebhookDelivery.attempts + 1, last_attempt_at=func.now(),
                        leased_until=func.now() + text(f"interval '{LEASE_SECONDS} seconds'"))
                .returning(WebhookDelivery.attempts))).scalar_one()
            picked.append((row.id, row.member_id, token))
            if len(picked) >= limit:
                break
        return picked


async def _post(url: str, raw: bytes, headers: dict) -> int:
    """DNS, connect, send and the response head under ONE deadline (round 1, C2: httpx's own timeout is per read,
    so a receiver dripping a byte at a time could hold the attempt for ever)."""
    budget = deadline_seconds()
    async with asyncio.timeout(budget):
        target, host_header, sni = await resolve_target(url)
        extensions = {"sni_hostname": sni} if sni else {}
        async with httpx.AsyncClient(timeout=budget, follow_redirects=False, trust_env=False) as client, \
                client.stream("POST", target, content=raw, headers={**headers, "Host": host_header},
                              extensions=extensions) as response:
            return response.status_code  # the body is never read


async def deliver(delivery_id: uuid.UUID, token: int) -> None:
    started = time.perf_counter()
    async with SessionLocal() as session:  # READ (no transaction left open)
        delivery = await session.get(WebhookDelivery, delivery_id)
        member = await session.get(Member, delivery.member_id)
        secret = await service.active_secret(session, delivery.member_id)
        secret_ciphertext = secret.secret_encrypted if secret is not None else None
        url = member.webhook_url
        from app.orders.models import Order
        order = await session.get(Order, delivery.order_id)
        authorised = await service.may_receive(session, member, order.clinic_member_id)
        raw = service.body_bytes(delivery.payload)
        event_id, event_type, member_id = delivery.event_id, delivery.event_type, delivery.member_id
        await session.rollback()
    status_code, error = None, None
    if not authorised:
        error = "NOT_AUTHORISED"  # the clinic revoked this app after the event was queued: never sent
    elif not url or secret_ciphertext is None:
        error = "NO_ENDPOINT"
    else:
        headers = {"Content-Type": "application/json", "User-Agent": "order-network-webhooks/1",
                   service.EVENT_ID_HEADER: str(event_id), service.EVENT_TYPE_HEADER: event_type,
                   service.SIGNATURE_HEADER: service.sign(crypto.decrypt(secret_ciphertext), raw)}
        try:
            status_code = await _post(url, raw, headers)            # CALL
        except Refused as refused:
            error = refused.code
        except (TimeoutError, httpx.TimeoutException):
            error = "TIMEOUT"
        except httpx.HTTPError as exc:
            error = type(exc).__name__[:40]
    ok = status_code is not None and 200 <= status_code < 300
    await _record(delivery_id, token, member_id, ok=ok, status_code=status_code, error=error)  # WRITE
    logger.info("webhook delivery %s member %s attempt %d → %s in %.0fms", delivery_id, member_id, token,
                status_code if status_code is not None else error, (time.perf_counter() - started) * 1000)


async def _record(delivery_id: uuid.UUID, token: int, member_id: uuid.UUID, *, ok: bool, status_code: int | None,
                  error: str | None) -> None:
    settings = get_settings()
    values: dict = {"last_status_code": status_code, "last_error": error, "leased_until": None}
    # Round 2 ruling: a 4xx other than 408/429 means the receiver refuses this request as it is — retrying the same
    # bytes 15 times only delays its other events; give up after WEBHOOK_MAX_ATTEMPTS_CLIENT_ERROR.
    refused = status_code is not None and 400 <= status_code < 500 and status_code not in (408, 429)
    if ok:
        values.update(status=DeliveryStatus.DELIVERED, delivered_at=func.now(), last_error=None)
    elif (token >= settings.WEBHOOK_MAX_ATTEMPTS or error in ("NO_ENDPOINT", "NOT_AUTHORISED")
          or (refused and token >= settings.WEBHOOK_MAX_ATTEMPTS_CLIENT_ERROR)):
        values["status"] = DeliveryStatus.FAILED
    else:
        values["available_at"] = func.now() + text(f"interval '{int(retry_delay(token))} seconds'")
    async with SessionLocal() as session, session.begin():
        recorded = (await session.execute(update(WebhookDelivery).where(
            WebhookDelivery.id == delivery_id, WebhookDelivery.attempts == token,
            WebhookDelivery.status == DeliveryStatus.PENDING).values(**values))).rowcount
        # Round 2: only an attempt that still held its lease may pause the member's other deliveries.
        if recorded and not ok and error not in ("NO_ENDPOINT", "NOT_AUTHORISED"):
            # Per-destination backoff (round 1, C2): the member's other deliveries pause too.
            pause = int(min(retry_delay(token), 300))
            await session.execute(update(WebhookDelivery).where(
                WebhookDelivery.member_id == member_id, WebhookDelivery.id != delivery_id,
                text("status = 'PENDING'")).values(available_at=func.greatest(
                    WebhookDelivery.available_at, func.now() + text(f"interval '{pause} seconds'"))))


async def _safe_deliver(delivery_id: uuid.UUID, token: int) -> None:
    try:
        await deliver(delivery_id, token)
    except Exception as exc:  # the lease expires and the attempt is retried
        logger.error("webhook delivery %s attempt %d crashed: %s", delivery_id, token, describe_exception(exc))


async def run(stop: asyncio.Event, *, idle: float = 1.0) -> None:
    """Keep up to WEBHOOK_CONCURRENCY deliveries in flight until ``stop``; then give the running ones
    WEBHOOK_STOP_GRACE_SECONDS and cancel the rest (round 1, C2)."""
    inflight: dict[asyncio.Task, tuple[uuid.UUID, uuid.UUID]] = {}
    while not stop.is_set():
        claimed: list = []
        try:
            claimed = await claim(get_settings().WEBHOOK_CONCURRENCY - len(inflight),
                                  busy_ids=frozenset(d for d, _m in inflight.values()),
                                  busy_members=frozenset(m for _d, m in inflight.values()))
        except Exception as exc:
            logger.error("webhook claim failed: %s", describe_exception(exc))
        for delivery_id, member_id, token in claimed:
            task = asyncio.create_task(_safe_deliver(delivery_id, token))
            inflight[task] = (delivery_id, member_id)
            task.add_done_callback(lambda t: inflight.pop(t, None))
        if not claimed:
            waiter = asyncio.create_task(stop.wait())
            await asyncio.wait({waiter, *inflight}, timeout=idle, return_when=asyncio.FIRST_COMPLETED)
            waiter.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await waiter
    if inflight:
        _done, pending = await asyncio.wait(set(inflight), timeout=get_settings().WEBHOOK_STOP_GRACE_SECONDS)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
