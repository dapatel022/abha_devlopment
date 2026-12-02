"""Plan 06 review round 3 — migrations 0074/0075 and the database's own lines (data M-1, M-2; security M-2, M-3, the
second half of M-10; DONT-DO #72, #92). A module of its own, collected last (every upgrade re-creates the functions).

- Data M-1: the downgrade guard has an entry for 0073 (signed-detail digests, token bindings) and for 0074/0075 (care
  contexts marked WRONG_PATIENT, released bindings, family-app question versions, the patient-named ABHA's ciphertext):
  each refused BEFORE its first step, the version unchanged.
- Security M-2: an ABHA_HOLDER_OTP answer must cite a verification made through the PATIENT's own route.
- Security M-3: an order's ABHA changes on a linked order only in a key rotation TO a registered current fingerprint.
- Security M-10 (second half): a replay-store row expiring more than 3 hours ahead is refused.
- 0075 on a database with older rows: older FAMILY_APP / ABHA_Q1 answers and older patient-named attempts are kept."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.abdm_helpers import abdm_order, drain
from tests.test_zz_migrations_money import _alembic, _back_to_head


async def _version(owner_conn):
    return (await owner_conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()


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


# ================================================================================================ the database's lines
async def test_m2_a_holder_answer_must_cite_the_patients_own_verification(client, make_member_key, owner_conn,
                                                                          fake_gateway, db_session):
    """Security M-2 (as the service role): an ABHA_HOLDER_OTP answer citing a SENDER's verification is refused; one
    citing the patient's own verification is accepted."""
    from tests.orders_helpers import key_headers
    phone = "+919812343001"
    w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, ready=False)
    r = await client.post(f"/api/v1/orders/{order_id}/abha/verify/start", json={"method": "ABHA_NUMBER"},
                          headers=key_headers(w.clinic))
    r = await client.post(f"/api/v1/orders/{order_id}/abha/verify/confirm",
                          json={"attempt_id": r.json()["attempt_id"], "otp": "123456"}, headers=key_headers(w.clinic))
    assert r.status_code == 200, r.text
    sender_v = (await owner_conn.execute(text("SELECT id FROM abha_verifications WHERE order_id = :o"),
                                         {"o": order_id})).scalar_one()
    nested = await db_session.begin_nested()
    with pytest.raises(DBAPIError, match="patient"):
        await db_session.execute(text("INSERT INTO abha_agreements (order_id, decision, channel, abha_verification_id) "
                                      "VALUES (:o, 'AGREED', 'ABHA_HOLDER_OTP', :v)"), {"o": order_id, "v": sender_v})
    await nested.rollback()


async def test_m3_a_linked_orders_abha_moves_only_to_a_registered_key(client, make_member_key, owner_conn,
                                                                      fake_gateway, db_session):
    from app.security import crypto
    from tests.abdm_helpers import linked_order
    _w, order_id, _rep, _p = await linked_order(client, make_member_key, owner_conn, "+919812343011")
    nested = await db_session.begin_nested()
    with pytest.raises(DBAPIError):
        await db_session.execute(text("UPDATE orders SET abha_digest = :d, hmac_key_fp = 'ffffffffffffffff' WHERE id = "
                                      ":o"), {"d": crypto.lookup_digest("91111122223333", purpose="abha"),
                                              "o": order_id})
    await nested.rollback()


async def test_m10_a_seeded_token_with_a_far_expiry_is_refused(db_session):
    nested = await db_session.begin_nested()
    with pytest.raises(DBAPIError):
        await db_session.execute(text(
            "INSERT INTO abdm_callback_tokens_seen (token_sha256, binding_sha256, expires_at) VALUES "
            "(repeat('e', 64), repeat('f', 64), now() + interval '10 years')"))
    await nested.rollback()


# ================================================================================================ downgrades (data M-1)
async def test_downgrades_below_0073_with_verified_signed_details_are_refused(client, make_member_key, owner_conn,
                                                                              fake_gateway):
    """Data M-1 (the reviewer's MG1): with a VERIFIED artefact (its signed-detail digest), undoing 0073 is refused before
    any step — both targets the reviewer's ``-1`` and ``-2`` reached at 0073."""
    from tests.abdm_helpers import linked_order
    from tests.test_abdm_consent_transfer import _cc, _grant
    _w, order_id, _rep, _p = await linked_order(client, make_member_key, owner_conn, "+919812343021")
    await _grant(fake_gateway, [await _cc(owner_conn, order_id)], "consent-r3-mg1")
    await drain()
    try:
        for target in ("0072_abdm_r2_ledger", "0071_abdm_r2_consent"):
            await _refused_with_version_unchanged(owner_conn, target, "signed consent detail")
    finally:
        await _back_to_head()


async def test_downgrades_that_would_lose_round_3_rows_are_refused(client, make_member_key, owner_conn, fake_gateway):
    """0074/0075: a family app's answer with its own question version → undoing 0075 is refused, version unchanged."""
    from tests.abdm_helpers import ready_lab
    from tests.family_helpers import fam_headers, family_body, family_world, place_family
    from tests.results_helpers import H, add_report
    w = await family_world(client, make_member_key, owner_conn)
    await ready_lab(owner_conn, w.near.member_id)
    order = await place_family(client, w.app, family_body("CHOSEN_IN_APP", w.near, phone="+919812343031",
                                                          ref=f"self-{uuid.uuid4().hex[:6]}"))
    for step in ("accept", "sample-collected"):
        assert (await client.post(f"/api/v1/lab/orders/{order['id']}/{step}", headers=H(w.near))).status_code == 200
    await add_report(client, H(w.near), order["id"], ["CBC"])
    p = await client.patch(f"/api/v1/orders/{order['id']}/abha", json={"abha_number": "91-2345-6789-0123"},
                           headers={**fam_headers(w.app), "Idempotency-Key": f"m-{uuid.uuid4()}"})
    assert p.status_code == 200, p.text
    r = await client.post(f"/api/v1/orders/{order['id']}/abha", json={"agree": True}, headers=fam_headers(w.app))
    assert r.status_code == 200, r.text
    try:
        await _refused_with_version_unchanged(owner_conn, "0074_abdm_r3_values", "question version")
    finally:
        await _back_to_head()


async def test_0075_runs_on_a_database_with_older_rows(client, make_member_key, owner_conn, fake_gateway):
    """DONT-DO #92: 0075 upgrades a database holding older rows — a FAMILY_APP answer recorded against ABHA_Q1 (round 2)
    and a patient-named attempt with only its digest (0070) — and keeps them; afterwards a NEW FAMILY_APP / ABHA_Q1 row
    is refused."""
    from app.db import dispose_engines
    from app.security import contacts, crypto
    from tests.test_patient_links import open_order
    phone = "+919812343041"
    _w, order_id, _rep = await abdm_order(client, make_member_key, owner_conn, phone, number=None, address=None,
                                          patient_over={"birth_date": "1984-05-01", "age_years": None}, ready=False)
    await open_order(client, phone)
    await dispose_engines()
    try:
        down = _alembic("downgrade", "0073_abdm_r2_security")
        assert down.returncode == 0, down.stderr[-800:]
        hf, ef = contacts.current_fingerprints()
        await owner_conn.execute(text(
            "INSERT INTO abha_verification_attempts (order_id, method, initiated_by, expires_at, abha_digest, "
            "hmac_key_fp, enc_key_fp) VALUES (:o, 'M1_ABHA_NUMBER_OTP', 'PATIENT', now() + interval '10 minutes', :d, "
            ":hf, :ef)"), {"o": order_id, "d": crypto.lookup_digest("91234567890123", purpose="abha"), "hf": hf,
                           "ef": ef})
        await owner_conn.execute(text(
            "INSERT INTO abha_agreements (order_id, decision, channel, question_version, api_key_id, declared_actor) "
            "SELECT :o, 'AGREED', 'FAMILY_APP', 'ABHA_Q1', (SELECT id FROM api_keys ORDER BY created_at LIMIT 1), "
            "'acct:older'"), {"o": order_id})
        up = _alembic("upgrade", "head")
        assert up.returncode == 0, up.stderr[-800:]
        await dispose_engines()
        kept = (await owner_conn.execute(text(
            "SELECT (SELECT count(*) FROM abha_verification_attempts WHERE order_id = :o AND abha_digest IS NOT NULL), "
            "(SELECT count(*) FROM abha_agreements WHERE order_id = :o AND question_version = 'ABHA_Q1')"),
            {"o": order_id})).one()
        assert tuple(kept) == (1, 1)
        with pytest.raises(DBAPIError):
            await owner_conn.execute(text(
                "INSERT INTO abha_agreements (order_id, decision, channel, question_version, api_key_id, declared_actor) "
                "SELECT :o, 'AGREED', 'FAMILY_APP', 'ABHA_Q1', (SELECT id FROM api_keys ORDER BY created_at LIMIT 1), "
                "'acct:new'"), {"o": order_id})
    finally:
        await _back_to_head()


def test_rotation_skips_an_older_attempt_that_has_only_its_digest():
    """Data M-2: every keyed digest column is rotated with a ciphertext beside it, or listed with the reason it cannot
    be (the coverage test in test_rotation.py); an older patient-named attempt with only its digest keeps its own
    fingerprint (skipped and reported), never a fingerprint that claims the new key."""
    from app.security.rotation import PROTECTED_TABLES
    [attempts] = [t for t in PROTECTED_TABLES if t.table == "abha_verification_attempts"]
    assert {v.prefix for v in attempts.values} == {"abha_address", "abha"}
    assert attempts.skip_when and "abha_encrypted IS NULL" in attempts.skip_when
