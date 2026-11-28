"""Plan 07 migrations run down and up against older rows (review round 3, N-2 / data M-5 / DONT-DO #92).

★ WHY A MODULE OF ITS OWN, NAMED TO RUN LAST: these tests run ``alembic downgrade`` / ``upgrade`` in the middle of the
  session. An upgrade re-creates every database function of the migrations it passes, so a database sabotage installed
  at the start of a session (mutation testing) is silently undone for every test that runs AFTER it (security review
  round 3 found three false survivors this way while the round-2 test sat in the middle of `test_billing_round2.py`).
  Collected last (``zz``), nothing in the billing modules runs after them; mutation runs may also deselect the module.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import date, datetime, timezone

from sqlalchemy import text

from tests.billing_helpers import approve_at, approved_lab
from tests.catalogue_helpers import OP
from tests.test_billing_schema import _raises


def _alembic(*args):
    from tests.conftest import TEST_MIGRATION_DATABASE_URL
    from tests.test_billing_schema import BACKEND
    env = {**os.environ, "MIGRATION_DATABASE_URL": TEST_MIGRATION_DATABASE_URL}
    return subprocess.run([sys.executable, "-m", "alembic", *args], cwd=str(BACKEND), env=env, capture_output=True,
                          text=True, timeout=300)


async def _back_to_head():
    from app.db import dispose_engines
    up = _alembic("upgrade", "head")
    await dispose_engines()
    assert up.returncode == 0, up.stderr[-800:]


async def test_sec_m1_the_migration_backfills_a_decision_record(make_member_key, owner_conn):
    from app.db import dispose_engines
    await dispose_engines()
    try:
        down = _alembic("downgrade", "0054_money_round1")
        assert down.returncode == 0, down.stderr[-800:]
        lab = await approved_lab(make_member_key, owner_conn, verified_at_sql="'2026-09-15T10:00:00+00'")
        # an existing counter that has moved (the gapless guard must not stop 0055's kind backfill — the live
        # migration of the dev database found it)
        await owner_conn.execute(text("INSERT INTO document_counters (series, financial_year, next_no) VALUES "
                                      "('NWC', '2026-27', 1)"))
        await owner_conn.execute(text("UPDATE document_counters SET next_no = 2 WHERE series = 'NWC'"))
        up = _alembic("upgrade", "head")
        assert up.returncode == 0, up.stderr[-800:]
        rows = (await owner_conn.execute(text(
            "SELECT occurred_at, detail ->> 'decision' FROM audit_events WHERE subject_id = :s AND "
            "action = 'member.verification_decided'"), {"s": str(lab.member_id)})).all()
        assert [(r[0], r[1]) for r in rows] == [(datetime(2026, 9, 15, 10, tzinfo=timezone.utc), "APPROVE")]
        start = (await owner_conn.execute(text("SELECT lab_billing_start(:l)"), {"l": lab.member_id})).scalar_one()
        assert start == date(2026, 9, 1)
        assert (await owner_conn.execute(text("SELECT kind || ':' || next_no FROM document_counters"))).scalar_one() \
            == "CREDIT_NOTE:2"
    finally:
        await _back_to_head()


async def test_data_m1_a_downgrade_below_0054_refuses_while_tds_payments_exist(client, operator_key, make_member_key,
                                                                              owner_conn):
    from app.db import dispose_engines
    lab = await approved_lab(make_member_key, owner_conn)
    r = await client.post(f"/api/v1/admin/billing/labs/{lab.member_id}/payments",
                          json={"amount_paise": 500, "method": "TDS_DEDUCTED", "reference": "CERT-DM1-0001",
                                "received_on": "2026-11-02", "tds_financial_year": "2026-27", "tds_quarter": 2},
                          headers=OP(operator_key))
    assert r.status_code == 201, r.text
    version = (await owner_conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
    await dispose_engines()
    try:
        down = _alembic("downgrade", "0053_webhook_replay")
        assert down.returncode != 0 and "TDS" in down.stderr and "Nothing was downgraded" in down.stderr
        assert (await owner_conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one() == version
    finally:
        await _back_to_head()


async def _start(owner_conn, lab_id):
    return (await owner_conn.execute(text("SELECT lab_billing_start(:l)"), {"l": lab_id})).scalar_one()


async def test_data_m5_the_0055_backfill_with_labs_in_every_state(make_member_key, owner_conn):
    """Data M-5: 0055 writes a decision record for every APPROVED lab without one (dated ``verified_at``, else its
    account's creation, else now) and for no other lab; every billing account's start month is unchanged."""
    from app.db import dispose_engines
    await dispose_engines()
    try:
        down = _alembic("downgrade", "0054_money_round1")
        assert down.returncode == 0, down.stderr[-800:]
        recorded = await approved_lab(make_member_key, owner_conn, name="Recorded Lab – TEST ONLY")
        await approve_at(owner_conn, recorded.member_id, datetime(2026, 8, 10, 9, tzinfo=timezone.utc))
        dated = await approved_lab(make_member_key, owner_conn, name="Dated Lab – TEST ONLY",
                                   verified_at_sql="'2026-09-15T10:00:00+00'")
        account_only = await approved_lab(make_member_key, owner_conn, name="Account Lab – TEST ONLY",
                                          verified_at_sql="NULL")
        bare = await approved_lab(make_member_key, owner_conn, name="Bare Lab – TEST ONLY", verified_at_sql="NULL")
        rejected = await approved_lab(make_member_key, owner_conn, name="Rejected Lab – TEST ONLY",
                                      verified_at_sql="'2026-07-01T10:00:00+00'")
        await owner_conn.execute(text("UPDATE members SET verification_status = 'REJECTED' WHERE id = :l"),
                                 {"l": rejected.member_id})
        again = await approved_lab(make_member_key, owner_conn, name="Re-approved Lab – TEST ONLY")
        await approve_at(owner_conn, again.member_id, datetime(2026, 8, 20, 9, tzinfo=timezone.utc))
        await approve_at(owner_conn, again.member_id, datetime(2026, 10, 20, 9, tzinfo=timezone.utc))
        with_accounts = (recorded, dated, account_only, again)
        for lab in with_accounts:
            await owner_conn.execute(text("INSERT INTO lab_billing_accounts (lab_member_id, billing_start_month) "
                                          "VALUES (:l, lab_billing_start(:l))"), {"l": lab.member_id})
        starts = {lab.member_id: (await owner_conn.execute(text(
            "SELECT billing_start_month FROM lab_billing_accounts WHERE lab_member_id = :l"), {"l": lab.member_id})
        ).scalar_one() for lab in with_accounts}
        assert starts[recorded.member_id] == date(2026, 8, 1) and starts[again.member_id] == date(2026, 8, 1)
        assert starts[dated.member_id] == date(2026, 9, 1)
        up = _alembic("upgrade", "head")
        assert up.returncode == 0, up.stderr[-800:]
        written = dict((await owner_conn.execute(text(
            "SELECT subject_id, count(*) FROM audit_events WHERE actor_user_id = 'migration:0055' GROUP BY 1"))).all())
        assert written == {str(dated.member_id): 1, str(account_only.member_id): 1, str(bare.member_id): 1}
        when = dict((await owner_conn.execute(text(
            "SELECT subject_id, occurred_at FROM audit_events WHERE actor_user_id = 'migration:0055'"))).all())
        assert when[str(dated.member_id)] == datetime(2026, 9, 15, 10, tzinfo=timezone.utc)
        created = (await owner_conn.execute(text("SELECT created_at FROM lab_billing_accounts WHERE lab_member_id = "
                                                 ":l"), {"l": account_only.member_id})).scalar_one()
        assert when[str(account_only.member_id)] == created
        for lab in with_accounts:                                      # every start month unchanged
            assert await _start(owner_conn, lab.member_id) == starts[lab.member_id], lab.member_id
            assert (await owner_conn.execute(text("SELECT billing_start_month FROM lab_billing_accounts WHERE "
                                                  "lab_member_id = :l"), {"l": lab.member_id})).scalar_one() \
                == starts[lab.member_id]
    finally:
        await _back_to_head()


async def test_0056_upgrades_older_payments_that_share_a_reference_and_keeps_its_own_rows(make_member_key, owner_conn,
                                                                                       db_session):
    """0056 on a database WITH older rows (DONT-DO #92): two live payments of one lab whose references are one transfer
    typed under two methods get distinct occurrences (the new unique key holds); afterwards the service role cannot add
    a third. A downgrade below 0056 is refused while a TDS certificate names its quarter or a hold was cancelled."""
    from app.db import dispose_engines
    await dispose_engines()
    lab = await approved_lab(make_member_key, owner_conn, name="Older Rows Lab – TEST ONLY")
    try:
        down = _alembic("downgrade", "0055_money_round2")
        assert down.returncode == 0, down.stderr[-800:]
        insert = ("INSERT INTO payments (lab_member_id, kind, amount_paise, method, provider, provider_ref, "
                  "received_on, recorded_by_actor_type, recorded_by) VALUES (:l, 'PAYMENT', 5000, "
                  "CAST(:m AS payment_method), 'manual', :r, '2026-11-02', 'OPERATOR', 'ops:x') RETURNING id")
        one = (await owner_conn.execute(text(insert), {"l": lab.member_id, "m": "UPI", "r": "REF-OLD-1"})).scalar_one()
        two = (await owner_conn.execute(text(insert), {"l": lab.member_id, "m": "BANK_TRANSFER", "r": "ref.old.1"})
               ).scalar_one()
        await owner_conn.execute(text(
            "INSERT INTO payments (lab_member_id, kind, amount_paise, method, provider, provider_ref, received_on, "
            "reverses_payment_id, reversal_reason, recorded_by_actor_type, recorded_by) VALUES (:l, 'REVERSAL', 5000, "
            "'BANK_TRANSFER', 'manual', 'ref.old.1', '2026-11-03', :p, 'ENTERED_IN_ERROR', 'OPERATOR', 'ops:x')"),
            {"l": lab.member_id, "p": two})
        up = _alembic("upgrade", "head")
        assert up.returncode == 0, up.stderr[-800:]
        rows = dict((await owner_conn.execute(text("SELECT id, occurrence FROM payments WHERE kind = 'PAYMENT'"))).all())
        assert sorted(rows.values()) == [1, 2] and rows[one] == 1
        reversal = (await owner_conn.execute(text("SELECT occurrence FROM payments WHERE kind = 'REVERSAL'"))
                    ).scalar_one()
        assert reversal == rows[two]
        await _raises(db_session, insert.replace(" RETURNING id", ""), {"l": lab.member_id, "m": "CHEQUE",
                                                                       "r": "REFOLD1"},
                      name="a reference is used again only after its earlier payments were reversed")
        await db_session.rollback()
        await owner_conn.execute(text(
            "INSERT INTO payments (lab_member_id, kind, amount_paise, method, provider, provider_ref, received_on, "
            "recorded_by_actor_type, recorded_by, tds_financial_year, tds_quarter) VALUES (:l, 'PAYMENT', 100, "
            "'TDS_DEDUCTED', 'manual', 'CERT-OLD-1', '2026-11-02', 'OPERATOR', 'ops:x', '2026-27', 2)"),
            {"l": lab.member_id})
        await dispose_engines()
        head = (await owner_conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
        refused = _alembic("downgrade", "0055_money_round2")
        assert refused.returncode != 0 and "Nothing was downgraded" in refused.stderr, refused.stderr[-800:]
        # Nothing at all was undone (the head is later than 0056 since plan 06).
        assert (await owner_conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one() == head
    finally:
        await _back_to_head()
