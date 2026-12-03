"""Plan WEB task B1b (O-5, ruling W-3): ``POST /api/v1/patient-links/renew {token}`` — "Text me a new link" from an
old link. Always ``202 {"status": "ACCEPTED"}``; a new link goes only to the order's own phone, only when no link of the
order still works, inside the per-order limits and (for results) the 90-day window. Each test names the mutation it
kills."""

from __future__ import annotations

import re
import statistics
import time

from sqlalchemy import text

from tests.orders_helpers import body, count, key_headers, latest_link, messages_to, place, world
from tests.results_helpers import H, add_report, at_sample
from tests.test_patient_links import open_order
from tests.test_web_self_link_base import new_link_texts, self_links

ACCEPTED = {"status": "ACCEPTED"}


async def renew(client, token: str):
    r = await client.post("/api/v1/patient-links/renew", json={"token": token})
    assert r.status_code == 202 and r.json() == ACCEPTED, r.text
    return r


async def expire_links(owner_conn, order_id) -> None:
    await owner_conn.execute(text("UPDATE patient_links SET expires_at = now() - interval '1 minute' WHERE order_id = :o"),
                             {"o": order_id})


async def peek(client, token: str) -> int:
    return (await client.post("/api/v1/patient-links/peek", json={"token": token})).status_code


def token_of(message: str) -> str:
    return re.search(r"(onp_[A-Za-z0-9_-]{43})", message).group(1)


async def results_order(client, make_member_key, owner_conn, phone: str, *, complete: bool):
    """An order with results (REPORT_READY after CBC, or COMPLETED after every test) and its RESULT link."""
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"] if complete else ["CBC"])
    return w, order_id, await latest_link(phone)


async def test_renew_expired_result_link_texts_a_new_result_link_to_the_order_phone(client, make_member_key,
                                                                                    owner_conn):
    phone = "+919812361001"
    _w, order_id, old = await results_order(client, make_member_key, owner_conn, phone, complete=False)
    await expire_links(owner_conn, order_id)
    assert await peek(client, old) == 404
    await renew(client, old)
    [sent] = await new_link_texts(phone)                      # to the order's own phone (messages_to reads by digest)
    new = token_of(sent)
    assert new != old and await peek(client, new) == 200 and await peek(client, old) == 404
    purpose = (await owner_conn.execute(text("SELECT purpose::text FROM patient_links WHERE order_id = :o AND "
                                             "requested_by_patient"), {"o": order_id})).scalar_one()
    assert purpose == "RESULT"


async def test_renew_completed_order_with_expired_result_link(client, make_member_key, owner_conn):
    """The main O-5 case: results came, the 30-day results link expired, the patient opens it again → a new results
    link that opens the results."""
    phone = "+919812361011"
    _w, order_id, old = await results_order(client, make_member_key, owner_conn, phone, complete=True)
    assert (await owner_conn.execute(text("SELECT status::text FROM orders WHERE id = :o"), {"o": order_id})
            ).scalar_one() == "COMPLETED"
    await expire_links(owner_conn, order_id)
    await renew(client, old)
    [sent] = await new_link_texts(phone)
    patient = await open_order(client, phone, token_of(sent))
    r = await client.get("/api/v1/patient/order/results", headers=patient)
    assert r.status_code == 200, r.text


async def test_renew_live_token_does_nothing(client, make_member_key, owner_conn):
    """*Kills:* renewing a link that still works (which would revoke it)."""
    phone = "+919812361021"
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    live = await latest_link(phone)
    await renew(client, live)
    assert await new_link_texts(phone) == [] and await self_links(owner_conn, o["id"]) == 0
    assert await peek(client, live) == 200


async def test_revoked_token_leaves_the_live_link_working(client, make_member_key, owner_conn):
    """The clinic resent (link 2); the old link 1 is revoked. Renewing link 1 sends nothing and link 2 keeps working.
    *Kills:* a renew that revokes the newest link."""
    phone = "+919812361031"
    w = await world(client, make_member_key, owner_conn)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    first = await latest_link(phone)
    r = await client.post(f"/api/v1/orders/{o['id']}/resend-link", headers=key_headers(w.clinic))
    assert r.status_code == 202
    second = await latest_link(phone)
    assert await peek(client, first) == 404
    await renew(client, first)
    assert await new_link_texts(phone) == [] and await peek(client, second) == 200


async def test_renew_outside_the_results_window_sends_nothing(client, make_member_key, owner_conn):
    """The newest report is 91 days old (the window is 90) → nothing; at 89 days → a link. *Kills:* no window, or a
    window on the oldest report."""
    phone = "+919812361041"
    _w, order_id, old = await results_order(client, make_member_key, owner_conn, phone, complete=True)
    await expire_links(owner_conn, order_id)
    await owner_conn.execute(text("UPDATE order_reports SET created_at = now() - interval '91 days' WHERE order_id = :o"),
                             {"o": order_id})
    await renew(client, old)
    assert await new_link_texts(phone) == []
    await owner_conn.execute(text("UPDATE order_reports SET created_at = now() - interval '89 days' WHERE order_id = :o"),
                             {"o": order_id})
    await renew(client, old)
    assert len(await new_link_texts(phone)) == 1


async def test_renew_choice_for_a_paused_sender_sends_nothing_but_a_result_link_still_goes(client, make_member_key,
                                                                                          owner_conn):
    """R-01: a suspended clinic's order waiting for a lab gets no new CHOICE link (nothing can be sent), but its order
    with results still gets a new RESULTS link (results continue)."""
    choice_phone, result_phone = "+919812361051", "+919812361052"
    w, result_id, result_old = await results_order(client, make_member_key, owner_conn, result_phone, complete=False)
    o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=choice_phone))
    choice_old = await latest_link(choice_phone)
    await expire_links(owner_conn, o["id"])
    await expire_links(owner_conn, result_id)
    await owner_conn.execute(text("UPDATE members SET suspended_at = now(), suspension_reason = 'COMPLAINT' WHERE id = "
                                  ":m"), {"m": w.clinic.member_id})
    await renew(client, choice_old)
    await renew(client, result_old)
    assert await new_link_texts(choice_phone) == []
    assert len(await new_link_texts(result_phone)) == 1


async def test_renew_answers_202_and_sends_nothing_for_unknown_malformed_cancelled_and_expired(client,
                                                                                               make_member_key,
                                                                                               owner_conn):
    phone = "+919812361061"
    w = await world(client, make_member_key, owner_conn)
    cancelled = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    cancelled_link = await latest_link(phone)
    r = await client.post(f"/api/v1/orders/{cancelled['id']}/cancel", json={"reason": "ORDERED_IN_ERROR"},
                          headers=key_headers(w.clinic))
    assert r.status_code == 200, r.text
    expired = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
    expired_link = await latest_link(phone)
    await owner_conn.execute(text("UPDATE orders SET status = 'EXPIRED' WHERE id = :o"), {"o": expired["id"]})
    await expire_links(owner_conn, expired["id"])
    for token in ("onp_" + "x" * 43, "nonsense", "", cancelled_link, expired_link):
        await renew(client, token)
    assert await new_link_texts(phone) == []
    assert await count(owner_conn, "SELECT count(*) FROM patient_links WHERE requested_by_patient") == 0


def _comparable(r) -> tuple:
    return r.status_code, r.content, sorted((k, v) for k, v in r.headers.items() if k.lower() != "date")


async def test_renew_hit_and_miss_identical_status_body_and_headers(client, make_member_key, owner_conn):
    """A renew that sends and one that does not answer byte-for-byte the same (status, body, every header but
    ``date``). *Kills:* a different body or a header only on a hit."""
    phone = "+919812361071"
    _w, order_id, old = await results_order(client, make_member_key, owner_conn, phone, complete=True)
    await expire_links(owner_conn, order_id)
    hit = await renew(client, old)
    assert len(await new_link_texts(phone)) == 1
    miss = await renew(client, "onp_" + "y" * 43)
    assert _comparable(hit) == _comparable(miss)


async def test_renew_timing_measured(client, make_member_key, owner_conn, capsys):
    """Owner note (OD-W3): the answer is identical, the TIME is not. Median of 50 hits (each a fresh order with an
    expired link) against 50 misses (unknown tokens) — recorded, not asserted equal (accepted in W-3)."""
    w = await world(client, make_member_key, owner_conn)
    tokens = []
    for i in range(50):
        phone = f"+9198123620{i:02d}"
        o = await place(client, key_headers(w.clinic), body(w.doctor_id, phone=phone))
        tokens.append(await latest_link(phone))
        await expire_links(owner_conn, o["id"])
    hits, misses = [], []
    for i, token in enumerate(tokens):
        started = time.perf_counter()
        await renew(client, token)
        hits.append(time.perf_counter() - started)
        started = time.perf_counter()
        await renew(client, "onp_" + f"{i:02d}" + "z" * 41)
        misses.append(time.perf_counter() - started)
    assert await count(owner_conn, "SELECT count(*) FROM patient_links WHERE requested_by_patient") == 50
    with capsys.disabled():
        print(f"\nRENEW TIMING: hit median {statistics.median(hits) * 1000:.1f} ms, miss median "
              f"{statistics.median(misses) * 1000:.1f} ms (50 each)")
    await messages_to("+919812362000")      # drain the worker so the queued texts do not leak into another test
