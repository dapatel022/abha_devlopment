"""Plan 06 review round 2 — migrations (fix list Q-6, Q-8; DONT-DO #72, #92, #94). A module of its own, collected last,
because every upgrade re-creates the database functions.

Q-6: migration 0065 never releases a real lab's HFR id silently — outside local/test, duplicate approved HFR ids make
it REFUSE with the list (the operator resolves them); in local/test the release with an audit row stays.
Q-8: the downgrade guard refuses, BEFORE its first step, every downgrade that would lose round-1/round-2 ABDM rows
(0065 CLINIC answers, 0066 discovery matches and ABDM-login bindings, and this round's own rows)."""

from __future__ import annotations

import os
import subprocess
import sys

from sqlalchemy import text

from tests.abdm_helpers import ABHA_NUMBER
from tests.test_zz_migrations_money import _alembic, _back_to_head


def _alembic_env(*args, **env):
    from tests.conftest import TEST_MIGRATION_DATABASE_URL
    from tests.test_billing_schema import BACKEND
    full = {**os.environ, "MIGRATION_DATABASE_URL": TEST_MIGRATION_DATABASE_URL, **env}
    return subprocess.run([sys.executable, "-m", "alembic", *args], cwd=str(BACKEND), env=full, capture_output=True,
                          text=True, timeout=300)


async def _version(owner_conn):
    return (await owner_conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()


async def _two_labs_on_one_hfr_id(make_member_key, owner_conn):
    from tests.catalogue_helpers import receivable_lab
    first = await receivable_lab(make_member_key, owner_conn, "HFR One – TEST ONLY")
    second = await receivable_lab(make_member_key, owner_conn, "HFR Two – TEST ONLY")
    await owner_conn.execute(text("UPDATE members SET hfr_id = NULL WHERE hfr_id = 'IN2919999999'"))
    for lab, when in ((first, "1 day"), (second, "1 hour")):
        await owner_conn.execute(text("UPDATE members SET hfr_id = 'IN2919999999', verified_at = now() - "
                                      f"interval '{when}' WHERE id = :m"), {"m": lab.member_id})
    return first, second


async def test_0065_refuses_duplicate_hfr_ids_outside_local_and_test(make_member_key, owner_conn):
    """Q-6 (spec Q-5, data Q-1): on a database with older rows (two approved labs on one HFR id below 0065), the
    upgrade REFUSES outside local/test, listing the labs, and the version stays; in local/test it releases the later
    lab's id with an audit row."""
    from app.db import dispose_engines
    await dispose_engines()
    try:
        down = _alembic("downgrade", "0064_abdm_r1_callbacks")
        assert down.returncode == 0, down.stderr[-800:]
        first, second = await _two_labs_on_one_hfr_id(make_member_key, owner_conn)
        refused = _alembic_env("upgrade", "head", ENVIRONMENT="production")
        assert refused.returncode != 0, refused.stdout[-400:]
        assert "IN2919999999" in refused.stderr and str(second.member_id) in refused.stderr, refused.stderr[-800:]
        assert await _version(owner_conn) == "0064_abdm_r1_callbacks"
        assert (await owner_conn.execute(text("SELECT count(*) FROM members WHERE hfr_id = 'IN2919999999'"))
                ).scalar_one() == 2
        by_argument = _alembic_env("-x", "hfr_duplicates=refuse", "upgrade", "head")
        assert by_argument.returncode != 0 and await _version(owner_conn) == "0064_abdm_r1_callbacks"
        up = _alembic("upgrade", "head")
        assert up.returncode == 0, up.stderr[-800:]
        holders = (await owner_conn.execute(text("SELECT id FROM members WHERE hfr_id = 'IN2919999999'"))
                   ).scalars().all()
        assert holders == [first.member_id]
        assert (await owner_conn.execute(text(
            "SELECT count(*) FROM audit_events WHERE action = 'member.hfr_id_released' AND subject_id = :s"),
            {"s": str(second.member_id)})).scalar_one() == 1
    finally:
        await _back_to_head()


async def _refused_with_version_unchanged(owner_conn, target, words):
    from app.db import dispose_engines
    await dispose_engines()
    before = await _version(owner_conn)
    result = _alembic("downgrade", target)
    after = await _version(owner_conn)
    await dispose_engines()
    assert result.returncode != 0, (target, result.stdout[-400:])
    assert words in result.stderr, (target, result.stderr[-600:])
    assert after == before, (target, before, after)


async def test_downgrades_that_would_lose_discovery_rows_are_refused_before_any_step(client, make_member_key,
                                                                                     owner_conn, fake_gateway):
    """Q-8 (data I-2, the reviewer's M1/M2 probes): with an ABHA-app link (discovery matches + an ABDM-login binding)
    every downgrade target through 0066 is refused, and the version is unchanged."""
    from tests.test_abdm_discovery import _order
    from tests.test_abdm_r1_discovery import _link_from_the_abha_app
    phone = "+919812338001"
    await _order(client, make_member_key, owner_conn, phone, verify=False)
    assert "error" not in await _link_from_the_abha_app(fake_gateway, phone, number=ABHA_NUMBER)
    try:
        # Named targets (a relative "-N" shifts with every new head): every target below 0071 crosses 0071, whose seen
        # tokens would be lost; every target below 0066 crosses 0066 too (the reviewer's -1..-3 at 0067).
        for target in ("0070_abdm_r2_correction", "0069_abdm_r2_discovery", "0068_abdm_r2_agreements",
                       "0067_abdm_r1_publication_clock", "0066_abdm_r1_discovery"):
            await _refused_with_version_unchanged(owner_conn, target, "callback tokens")
        for target in ("0065_abdm_r1_publish", "0064_abdm_r1_callbacks"):
            await _refused_with_version_unchanged(owner_conn, target, "discovery")
    finally:
        await _back_to_head()


async def test_a_downgrade_that_would_lose_old_clinic_answers_is_refused(client, make_member_key, owner_conn,
                                                                         fake_gateway):
    """Q-8: an older CLINIC agreement row (round 1 wrote them) → the 0065 downgrade (whose CHECK has no CLINIC) is
    refused before its first step."""
    from tests.abdm_helpers import abdm_order, patient_answers, patient_verifies
    phone = "+919812338011"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, ready=False)
    await patient_verifies(client, await patient_answers(client, phone))
    vid = (await owner_conn.execute(text("SELECT id FROM abha_verifications WHERE order_id = :o"),
                                    {"o": order_id})).scalar_one()
    await owner_conn.execute(text("ALTER TABLE abha_agreements DISABLE TRIGGER trg_abha_agreements_no_clinic"))
    try:
        await owner_conn.execute(text(
            "INSERT INTO abha_agreements (order_id, decision, channel, abha_verification_id) VALUES (:o, 'AGREED', "
            "'CLINIC', :v)"), {"o": order_id, "v": vid})
    finally:
        await owner_conn.execute(text("ALTER TABLE abha_agreements ENABLE TRIGGER trg_abha_agreements_no_clinic"))
    try:
        await _refused_with_version_unchanged(owner_conn, "0064_abdm_r1_callbacks", "CLINIC")
    finally:
        await _back_to_head()
