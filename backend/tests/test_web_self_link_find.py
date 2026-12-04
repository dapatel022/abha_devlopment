"""Plan WEB task B1c (O-5, ruling W-3): ``POST /api/v1/patient-links/find {phone, short_ref}`` — "Lost your link?".
The order is found by a PRIMARY-KEY RANGE from the reference's 8 hex digits and the phone's digest; a new link goes to
the ORDER's phone only, under the per-order limits. Always ``202 {"status": "ACCEPTED"}``. Each test names the mutation
it kills."""

from __future__ import annotations

import statistics
import time
import uuid

from sqlalchemy import select, text

from tests.orders_helpers import body, count, key_headers, messages_to, place, world
from tests.test_patient_links import open_order
from tests.test_web_self_link_base import age_self_links, new_link_texts, self_links
from tests.test_web_self_link_renew import ACCEPTED, _comparable, expire_links, results_order, token_of


def ref_of(order_id: str) -> str:
    head = order_id.replace("-", "")[:8].upper()
    return f"{head[:4]}-{head[4:]}"


async def find(client, phone: str, ref: str):
    r = await client.post("/api/v1/patient-links/find", json={"phone": phone, "short_ref": ref})
    assert r.status_code == 202 and r.json() == ACCEPTED, r.text
    return r


async def test_find_by_phone_and_short_ref_texts_only_the_order_phone(client, make_member_key, owner_conn):
    phone = "+919812363001"
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    await find(client, "98123 63001", ref_of(o["id"]))
    [sent] = await new_link_texts(phone)
    patient = await open_order(client, phone, token_of(sent))
    assert (await client.get("/api/v1/patient/order", headers=patient)).json()["id"] == o["id"]
    row = (await owner_conn.execute(text("SELECT purpose::text, requested_by_patient FROM patient_links WHERE order_id = :o "
                                         "AND revoked_at IS NULL"), {"o": o["id"]})).one()
    assert tuple(row) == ("CHOICE", True)


async def test_find_completed_order_with_expired_result_link_sends_a_result_link(client, make_member_key, owner_conn):
    phone = "+919812363011"
    _w, order_id, _old = await results_order(client, make_member_key, owner_conn, phone, complete=True)
    await expire_links(owner_conn, order_id)
    await find(client, phone, ref_of(order_id).lower())
    [sent] = await new_link_texts(phone)
    patient = await open_order(client, phone, token_of(sent))
    assert (await client.get("/api/v1/patient/order/results", headers=patient)).status_code == 200


async def test_find_wrong_phone_or_ref_same_answer_and_nothing_sent(client, make_member_key, owner_conn):
    """A hit and every kind of miss answer identically (status, body, headers except ``date``); misses send nothing.
    *Kills:* a different answer for a miss."""
    phone, other = "+919812363021", "+919812363022"
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    await place(client, key_headers(w.clinic), body(w.doctor_id, phone=other))
    ref = ref_of(o["id"])
    wrong_ref = ("0000-0000" if ref != "0000-0000" else "1111-1111")
    misses = [await find(client, other, ref), await find(client, phone, wrong_ref), await find(client, "12345", ref),
              await find(client, phone, "not-a-ref"), await find(client, "", "")]
    assert await new_link_texts(phone) == [] and await new_link_texts(other) == []
    hit = await find(client, phone, ref)
    assert len(await new_link_texts(phone)) == 1
    for miss in misses:
        assert _comparable(miss) == _comparable(hit)


async def test_find_uses_the_primary_key_index(client, make_member_key, owner_conn, db_session):
    """The candidates are read through an index with the id as a UUID RANGE, never by a text match that scans the table.
    Sequential scans are switched off for this one statement so the small test table cannot hide a plan that could
    not use an index at all. Which index the planner picks (``orders_pkey`` on the id range, or the phone index with the
    range as a filter) depends on the table's statistics in that run, so it is not asserted for the whole query
    (DONT-DO #148); the id range alone must be able to use ``orders_pkey``. *Kills:* a ``LIKE`` / text-prefix match on
    the id."""
    from app.orders.self_link import candidates_query
    from app.security import contacts
    phone = "+919812363031"
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    query = candidates_query(o["id"].replace("-", "")[:8], contacts.phone_digests(phone))
    compiled = query.compile(dialect=db_session.bind.dialect, compile_kwargs={"literal_binds": True})
    await db_session.execute(text("SET LOCAL enable_seqscan = off"))
    plan = "\n".join((await db_session.execute(text(f"EXPLAIN {compiled}"))).scalars())
    assert "Seq Scan" not in plan, plan
    assert "(id)::text" not in plan and "~~" not in plan, plan          # never a text match on the id
    assert f"id >= '{o['id'][:8]}-0000-0000-0000-000000000000'::uuid" in plan, plan
    from app.orders.models import Order
    id_range = query.whereclause.clauses[0]                               # the id range on its own
    id_only = select(Order.id).where(id_range).compile(
        dialect=db_session.bind.dialect, compile_kwargs={"literal_binds": True})
    id_plan = "\n".join((await db_session.execute(text(f"EXPLAIN {id_only}"))).scalars())
    assert "orders_pkey" in id_plan, id_plan
    assert [r.id for r in (await db_session.execute(query)).scalars()] == [uuid.UUID(o["id"])]


async def test_find_any_case_and_separators(client, make_member_key, owner_conn):
    """``ABCD-EFGH`` typed in any case, with spaces, dots, slashes or none."""
    from app.orders.self_link import normalise_short_ref
    for typed in ("ABCD-EF12", "abcd ef12", "AbCd.Ef12", " abcd/ef12 ", "abcdef12", "ab-cd_ef-12"):
        assert normalise_short_ref(typed) == "abcdef12", typed
    for typed in ("ABCD-EF1", "ABCD-EF123", "GHIJ-KLMN", "", "abcd—ef12", "ab+cdef12"):
        assert normalise_short_ref(typed) is None, typed
    phone = "+919812363041"
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    head = o["id"].replace("-", "")[:8]
    await find(client, phone, f" {head[:4].upper()} {head[4:].lower()} ")
    assert len(await new_link_texts(phone)) == 1


async def test_find_respects_the_per_order_limits(client, make_member_key, owner_conn):
    """Find and renew share the order's own counter: 10 minutes apart, 2 per India day."""
    phone = "+919812363051"
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    for _ in range(2):
        await find(client, phone, ref_of(o["id"]))
    assert await self_links(owner_conn, o["id"]) == 1
    await age_self_links(owner_conn, o["id"], 11)
    await find(client, phone, ref_of(o["id"]))
    await age_self_links(owner_conn, o["id"], 11)
    await find(client, phone, ref_of(o["id"]))
    assert await self_links(owner_conn, o["id"]) == 2
    assert len(await new_link_texts(phone)) == 2


async def test_find_never_texts_a_phone_typed_by_the_requester_unless_it_is_the_orders_phone(client, make_member_key,
                                                                                             owner_conn):
    """The typed number only FINDS the order: typed in another spelling it still reaches only the order's phone, and a
    different number finds nothing and texts nobody. *Kills:* texting the typed number."""
    phone = "+919812363061"
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    before = await count(owner_conn, "SELECT count(*) FROM outgoing_messages")
    await find(client, "+919812363069", ref_of(o["id"]))                # a stranger's number with the right reference
    assert await count(owner_conn, "SELECT count(*) FROM outgoing_messages") == before
    await find(client, "0 98123-63061", ref_of(o["id"]))
    await messages_to(phone)
    rows = (await owner_conn.execute(text("SELECT destination_mask, destination_digest FROM outgoing_messages WHERE "
                                          "template = 'PATIENT_NEW_LINK'"))).all()
    from app.security import contacts
    assert [r.destination_digest for r in rows] == [contacts.phone_digests(phone)[0]]


async def test_find_timing_measured(client, make_member_key, owner_conn, capsys):
    """Owner note (OD-W3): median of 50 hits (each a fresh order) against 50 misses (a wrong reference) — recorded, not
    asserted equal (accepted in W-3)."""
    w = await world(client, make_member_key, owner_conn)
    orders = []
    for i in range(50):
        phone = f"+9198123640{i:02d}"
        orders.append((phone, (await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone)))["id"]))
    hits, misses = [], []
    for phone, order_id in orders:
        started = time.perf_counter()
        await find(client, phone, ref_of(order_id))
        hits.append(time.perf_counter() - started)
        started = time.perf_counter()
        await find(client, phone, "0000-0000")
        misses.append(time.perf_counter() - started)
    assert await count(owner_conn, "SELECT count(*) FROM patient_links WHERE requested_by_patient") == 50
    with capsys.disabled():
        print(f"\nFIND TIMING: hit median {statistics.median(hits) * 1000:.1f} ms, miss median "
              f"{statistics.median(misses) * 1000:.1f} ms (50 each)")
    await messages_to("+919812364000")
