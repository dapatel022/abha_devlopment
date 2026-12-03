import asyncio
import uuid
from collections import Counter
from datetime import datetime, timezone

import pytest
from sqlalchemy import select, text

from app.audit.service import AuditPolicyError
from app.db import SessionLocal
from app.outbox import worker
from app.outbox.models import OutboxEvent, OutboxStatus
from app.outbox.service import enqueue


@pytest.fixture
def handlers(monkeypatch):
    """Isolated handler registry for one test."""
    registry: dict = {}
    monkeypatch.setattr(worker, "HANDLERS", registry)
    return registry


async def _enqueue_committed(event_type="test.event", payload=None) -> uuid.UUID:
    async with SessionLocal() as s:
        e = await enqueue(s, event_type=event_type, payload=payload or {"order_id": str(uuid.uuid4())})
        await s.commit()
        return e.id


async def _get(event_id) -> OutboxEvent:
    async with SessionLocal() as s:
        return (await s.execute(select(OutboxEvent).where(OutboxEvent.id == event_id))).scalar_one()


async def test_enqueue_in_rolled_back_transaction_leaves_nothing(owner_conn):
    async with SessionLocal() as s:
        await enqueue(s, event_type="test.event", payload={"order_id": "x"})
        await s.rollback()
    assert (await owner_conn.execute(text("SELECT count(*) FROM outbox_events"))).scalar_one() == 0


async def test_member_created_event_is_written_with_the_member(client, operator_key, owner_conn):
    r = await client.post("/api/v1/admin/members", json={"kind": "LAB", "legal_name": "Outbox Lab – TEST ONLY"},
                          headers={"X-API-Key": operator_key.raw, "X-Actor-Id": "ops:test"})
    member_id = r.json()["id"]
    row = (await owner_conn.execute(text(
        "SELECT event_type, payload, member_id::text AS member_id, status FROM outbox_events"))).one()
    assert row.event_type == "member.created" and row.member_id == member_id
    assert row.payload == {"member_id": member_id, "kind": "LAB"} and row.status == "PENDING"


async def test_run_once_processes_and_marks_done(handlers):
    calls = []

    @worker.register("test.event")
    async def _h(session, event):
        calls.append(event.id)

    event_id = await _enqueue_committed()
    assert await worker.run_once() == 1
    row = await _get(event_id)
    assert calls == [event_id] and row.status == OutboxStatus.DONE and row.processed_at is not None


async def test_handler_writes_commit_with_the_event(handlers, owner_conn):
    marker = str(uuid.uuid4())

    @worker.register("test.event")
    async def _h(session, event):
        await session.execute(text(
            "INSERT INTO audit_events (actor_type, action, subject_type, subject_id, detail) "
            "VALUES ('SYSTEM', 'handler.wrote', 'probe', :m, '{}')"), {"m": marker})

    await _enqueue_committed()
    await worker.run_once()
    assert (await owner_conn.execute(text("SELECT status FROM outbox_events"))).scalar_one() == "DONE"
    assert (await owner_conn.execute(text("SELECT count(*) FROM audit_events WHERE subject_id = :m"),
                                     {"m": marker})).scalar_one() == 1


async def test_failing_handler_is_retried_later_not_lost(handlers):
    @worker.register("test.event")
    async def _h(session, event):
        raise RuntimeError("provider down")

    event_id = await _enqueue_committed()
    await worker.run_once()
    row = await _get(event_id)
    assert row.status == OutboxStatus.PENDING and row.attempts == 1
    assert row.available_at > datetime.now(timezone.utc)
    assert row.last_error.startswith("RuntimeError")
    assert "provider down" not in row.last_error  # messages can carry values; only class names are kept
    assert await worker.run_once() == 0  # not due yet


async def test_failed_handler_work_is_rolled_back(handlers, owner_conn):
    @worker.register("test.event")
    async def _h(session, event):
        await session.execute(text(
            "INSERT INTO audit_events (actor_type, action, subject_type, subject_id, detail) "
            "VALUES ('SYSTEM', 'half.done', 'x', 'y', '{}')"))
        raise RuntimeError("after a write")

    await _enqueue_committed()
    await worker.run_once()
    assert (await owner_conn.execute(text(
        "SELECT count(*) FROM audit_events WHERE action = 'half.done'"))).scalar_one() == 0


async def test_event_fails_after_max_attempts(handlers, owner_conn):
    @worker.register("test.event")
    async def _h(session, event):
        raise RuntimeError("still down")

    event_id = await _enqueue_committed()
    for _ in range(worker.MAX_ATTEMPTS):
        await owner_conn.execute(text("UPDATE outbox_events SET available_at = now() - interval '1 second'"))
        await worker.run_once()
    row = await _get(event_id)
    assert row.status == OutboxStatus.FAILED and row.attempts == worker.MAX_ATTEMPTS


async def test_unknown_event_type_is_retried_not_dropped(handlers):
    """A newer API can enqueue an event type an older worker does not know yet (rolling deploy)."""
    event_id = await _enqueue_committed(event_type="nobody.listens")
    await worker.run_once()
    row = await _get(event_id)
    assert row.status == OutboxStatus.PENDING and row.attempts == 1 and row.last_error == "NO_HANDLER"


async def test_two_workers_never_handle_the_same_event(handlers):
    seen = Counter()

    @worker.register("test.event")
    async def _h(session, event):
        await asyncio.sleep(0.01)
        seen[event.id] += 1

    ids = [await _enqueue_committed() for _ in range(30)]
    processed = 0
    while processed < 30:
        a, b = await asyncio.gather(worker.run_once(batch_size=7), worker.run_once(batch_size=7))
        assert a + b > 0
        processed += a + b
    assert set(seen) == set(ids) and all(n == 1 for n in seen.values())


async def test_long_error_description_is_bounded(handlers):
    @worker.register("test.event")
    async def _h(session, event):
        raise ValueError("x" * 1000)

    event_id = await _enqueue_committed()
    await worker.run_once()
    assert len((await _get(event_id)).last_error) <= 500


async def test_payload_with_identifier_is_refused(owner_conn):
    async with SessionLocal() as s:
        with pytest.raises(AuditPolicyError):
            await enqueue(s, event_type="test.event", payload={"phone": "9876543210"})
    assert (await owner_conn.execute(text("SELECT count(*) FROM outbox_events"))).scalar_one() == 0


async def test_real_worker_process_delivers_registered_events(owner_conn):
    """Runs the worker exactly as deployed. Found live: `python -m app.outbox.worker`
    loaded the module twice (__main__ and app.outbox.worker), handlers registered on
    one copy while the loop read the other, and every event failed NO_HANDLER."""
    import os
    import subprocess
    import sys
    from pathlib import Path

    event_id = await _enqueue_committed(event_type="member.created",
                                        payload={"member_id": str(uuid.uuid4()), "kind": "LAB"})
    proc = subprocess.Popen([sys.executable, "-m", "app.outbox.worker"],
                            cwd=str(Path(__file__).resolve().parents[1]), env=dict(os.environ),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        import time
        status = None
        deadline = time.monotonic() + 60            # a deadline, not a count: a loaded host starts slowly
        while time.monotonic() < deadline and proc.poll() is None:
            status = (await owner_conn.execute(text("SELECT status FROM outbox_events WHERE id = :id"),
                                               {"id": event_id})).scalar_one()
            if status != "PENDING":
                break
            await asyncio.sleep(0.2)
    finally:
        proc.terminate()
        out, _ = proc.communicate(timeout=10)
    assert status == "DONE", out
    assert proc.returncode == 0, out


async def test_crashed_worker_mid_event_is_counted_and_retried_after_the_lease(handlers, owner_conn):
    calls = []

    @worker.register("test.event")
    async def _h(session, event):
        calls.append(event.attempts)

    event_id = await _enqueue_committed()
    claimed = await worker._claim()           # a worker claims the event, then dies before finishing
    assert claimed is not None and claimed[0] == event_id
    row = await _get(event_id)
    assert row.attempts == 1 and row.status == OutboxStatus.PENDING
    # the lease on the DATABASE clock (DONT-DO #30): the host clock may run a millisecond behind it (2026-12-02: 300.001)
    lease = (await owner_conn.execute(text("SELECT EXTRACT(EPOCH FROM available_at - clock_timestamp()) FROM outbox_events "
                                           "WHERE id = :e"), {"e": event_id})).scalar_one()
    assert worker.LEASE_SECONDS - 30 < float(lease) <= worker.LEASE_SECONDS
    assert await worker.run_once() == 0       # still leased: nobody else picks it up
    await owner_conn.execute(text("UPDATE outbox_events SET available_at = now() - interval '1 second'"))
    assert await worker.run_once() == 1       # lease expired: retried
    row = await _get(event_id)
    assert row.status == OutboxStatus.DONE and row.attempts == 2 and calls == [2]


async def test_slow_handler_times_out_and_is_retried(handlers, monkeypatch):
    monkeypatch.setattr(worker, "HANDLER_TIMEOUT_SECONDS", 0.2)

    @worker.register("test.event")
    async def _h(session, event):
        await asyncio.sleep(2)

    event_id = await _enqueue_committed()
    await worker.run_once()
    row = await _get(event_id)
    assert row.status == OutboxStatus.PENDING and row.attempts == 1 and row.last_error.startswith("TimeoutError")


async def test_db_error_in_handler_leaves_no_values_in_last_error(handlers):
    sentinel = "98765-43210-SENTINEL"

    @worker.register("test.event")
    async def _h(session, event):
        await session.execute(text("SELECT CAST(:v AS uuid)"), {"v": sentinel})

    event_id = await _enqueue_committed()
    await worker.run_once()
    row = await _get(event_id)
    assert sentinel not in row.last_error and "DataError" in row.last_error


async def test_a_worker_that_lost_its_lease_cannot_mark_done(handlers, owner_conn):
    @worker.register("test.event")
    async def _h(session, event):
        # Another worker re-claimed the event meanwhile (attempts moved on).
        await owner_conn.execute(text("UPDATE outbox_events SET attempts = attempts + 1"))

    event_id = await _enqueue_committed()
    await worker.run_once()
    row = await _get(event_id)
    assert row.status == OutboxStatus.PENDING and row.attempts == 2


def test_retries_spread_over_more_than_a_day():
    delays = [worker.retry_delay(n, rng=lambda: 0.5) for n in range(1, worker.MAX_ATTEMPTS)]
    assert delays == sorted(delays)
    assert max(delays) == worker.MAX_BACKOFF_SECONDS
    assert sum(delays) > 24 * 3600
    low, high = worker.retry_delay(3, rng=lambda: 0.0), worker.retry_delay(3, rng=lambda: 1.0)
    assert low < high  # jitter


async def test_requeue_failed_events(handlers, owner_conn):
    from app.outbox.service import outbox_counts, requeue_failed

    event_id = await _enqueue_committed()
    await owner_conn.execute(text("UPDATE outbox_events SET status = 'FAILED', attempts = 15"))
    async with SessionLocal() as s:
        assert (await outbox_counts(s))["FAILED"] == 1
        assert await requeue_failed(s, event_type="test.event") == 1
        await s.commit()
    row = await _get(event_id)
    assert row.status == OutboxStatus.PENDING and row.attempts == 0
