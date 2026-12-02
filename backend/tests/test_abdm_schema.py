"""Plan 06 task A2: the ABDM schema — the request ledger, the inbox, care contexts, consent artefacts, transfers,
verifications and lab profiles: append-only where the audit needs it, every granted UPDATE column guarded by a
transition trigger (DONT-DO #53), protected values rotated (P6-34), trigger functions with a fixed search_path (#76)."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from tests.abdm_helpers import (
    ABHA_ADDRESS,
    ABHA_DIGITS,
    HFR_A,
    insert_callback,
    insert_request,
    lab_with_hfr,
    protected,
)
from tests.results_helpers import H, add_report, at_sample
from tests.test_billing_schema import _raises


async def _order_with_report(client, make_member_key, owner_conn, phone="+919812306001"):
    w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone)
    rep = await add_report(client, H(w.near), order_id, ["CBC", "HBA1C", "LIPID"])
    return w, uuid.UUID(order_id), uuid.UUID(rep["id"])


def _reference() -> str:
    import base64
    import secrets
    return "RHX" + base64.b32encode(secrets.token_bytes(10)).decode()[:10]


async def _service():
    from app.db import SessionLocal
    return SessionLocal()


async def _care_context(owner_conn, order_id, lab_id, *, state="PENDING_TOKEN") -> uuid.UUID:
    a = protected(ABHA_ADDRESS, "abha_address")
    cc = uuid.uuid4()
    await owner_conn.execute(text(
        "INSERT INTO abdm_care_contexts (id, order_id, lab_member_id, reference, display, abha_address_digest, "
        "abha_address_encrypted, hmac_key_fp, enc_key_fp, state) VALUES (:id, :o, :l, :r, 'Lab report, LabA NET, "
        "01 Dec 2026', :d, :e, :hf, :ef, :s)"),
        {"id": cc, "o": order_id, "l": lab_id, "r": _reference(), "d": a["digest"],
         "e": a["encrypted"], "hf": a["hf"], "ef": a["ef"], "s": state})
    return cc


async def _append_only_rows(owner_conn, order_id, lab_id, report_id) -> dict[str, uuid.UUID]:
    await lab_with_hfr(owner_conn, lab_id)
    a = protected(ABHA_ADDRESS, "abha_address")
    n = protected(ABHA_DIGITS, "abha")
    ids: dict[str, uuid.UUID] = {}
    ids["abdm_link_tokens"] = uuid.uuid4()
    await owner_conn.execute(text(
        "INSERT INTO abdm_link_tokens (id, lab_member_id, abha_address_digest, abha_address_encrypted, token_encrypted, "
        "hmac_key_fp, enc_key_fp, expires_at) VALUES (:id, :l, :d, :e, :t, :hf, :ef, now() + interval '180 days')"),
        {"id": ids["abdm_link_tokens"], "l": lab_id, "d": a["digest"], "e": a["encrypted"],
         "t": protected("tok", "abha")["encrypted"], "hf": a["hf"], "ef": a["ef"]})
    cc = await _care_context(owner_conn, order_id, lab_id)
    ids["abdm_care_context_events"] = uuid.uuid4()
    await owner_conn.execute(text("INSERT INTO abdm_care_context_events (id, care_context_id, kind, root_report_id) "
                                  "VALUES (:id, :cc, 'LINK_REQUESTED', :r)"),
                             {"id": ids["abdm_care_context_events"], "cc": cc, "r": report_id})
    ids["abdm_consent_artefacts"] = uuid.uuid4()
    await owner_conn.execute(text(
        "INSERT INTO abdm_consent_artefacts (id, consent_id, lab_member_id, facility_id, hip_id, schema_version, "
        "purpose_code, hiu_id, hi_types, access_mode, date_from, date_to, data_erase_at, care_contexts, "
        "patient_abha_address_digest, patient_abha_address_encrypted, raw_encrypted, hmac_key_fp, enc_key_fp) VALUES "
        "(:id, :c, :l, :f, :f, '1.0', 'CAREMGT', 'HIU-1', ARRAY['DiagnosticReport'], 'VIEW', now() - interval '1 year', "
        "now(), now() + interval '30 days', '[]'::jsonb, :d, :e, :raw, :hf, :ef)"),
        {"id": ids["abdm_consent_artefacts"], "c": str(uuid.uuid4()), "l": lab_id, "f": HFR_A, "d": a["digest"],
         "e": a["encrypted"], "raw": protected("{}", "abha")["encrypted"], "hf": a["hf"], "ef": a["ef"]})
    ids["abdm_consent_events"] = uuid.uuid4()
    await owner_conn.execute(text("INSERT INTO abdm_consent_events (id, consent_id, status) VALUES (:id, 'c-1', "
                                  "'GRANTED')"), {"id": ids["abdm_consent_events"]})
    transfer = uuid.uuid4()
    await owner_conn.execute(text(
        "INSERT INTO abdm_hi_transfers (id, transaction_id, consent_id, lab_member_id, date_from, date_to, status, "
        "deadline_at, refuse_code) VALUES (:id, :t, 'c-1', :l, now() - interval '1 day', now(), 'REFUSED', "
        "now() + interval '20 minutes', 'ABDM-1063')"), {"id": transfer, "t": str(uuid.uuid4()), "l": lab_id})
    ids["abdm_hi_transfer_items"] = uuid.uuid4()
    await owner_conn.execute(text(
        "INSERT INTO abdm_hi_transfer_items (id, transfer_id, care_context_reference, hi_status, reason, "
        "root_report_ids) VALUES (:id, :t, 'RHX0000000000', 'ERRORED', 'NOT_OURS', ARRAY[]::uuid[])"),
        {"id": ids["abdm_hi_transfer_items"], "t": transfer})
    ids["abha_verifications"] = uuid.uuid4()
    key_id = (await owner_conn.execute(text("SELECT id FROM api_keys LIMIT 1"))).scalar_one()
    await owner_conn.execute(text(
        "INSERT INTO abha_verifications (id, order_id, method, abha_digest, abha_encrypted, abha_mask, "
        "abha_address_digest, abha_address_encrypted, abha_address_mask, kyc_verified, api_key_id, declared_actor, "
        "hmac_key_fp, enc_key_fp) VALUES (:id, :o, 'M1_ABHA_NUMBER_OTP', :nd, :ne, 'XXXX-XXXX-XX-0123', :d, :e, "
        "'m*********@sbx', true, :k, 'desk-1', :hf, :ef)"),
        {"id": ids["abha_verifications"], "o": order_id, "nd": n["digest"], "ne": n["encrypted"], "d": a["digest"],
         "e": a["encrypted"], "k": key_id, "hf": a["hf"], "ef": a["ef"]})
    return ids


async def test_append_only_tables_refuse_update_and_delete(client, make_member_key, owner_conn):
    w, order_id, report_id = await _order_with_report(client, make_member_key, owner_conn)
    ids = await _append_only_rows(owner_conn, order_id, w.near.member_id, report_id)
    # A column that is NOT a protected value, per table (protected values may change only with a key rotation).
    plain = {"abdm_link_tokens": "expires_at = now()", "abdm_care_context_events": "kind = 'LINKED'",
             "abdm_consent_artefacts": "purpose_code = 'BTG'", "abdm_consent_events": "status = 'REVOKED'",
             "abdm_hi_transfer_items": "hi_status = 'DELIVERED'", "abha_verifications": "kyc_verified = false"}
    async with await _service() as s:
        for table, row_id in ids.items():
            await _raises(s, f"UPDATE {table} SET {plain[table]} WHERE id = :i", {"i": row_id})
            await _raises(s, f"DELETE FROM {table} WHERE id = :i", {"i": row_id})
    # Even the owner cannot rewrite an append-only row's facts (the triggers apply to every role).
    await _raises(owner_conn, "UPDATE abdm_consent_events SET status = 'REVOKED' WHERE id = :i",
                  {"i": ids["abdm_consent_events"]})
    # A protected value may not be swapped without a key rotation (another row's ciphertext, same fingerprints).
    async with await _service() as s:
        await _raises(s, "UPDATE abha_verifications SET abha_address_encrypted = :e WHERE id = :i",
                      {"e": protected("other.person@sbx", "abha_address")["encrypted"],
                       "i": ids["abha_verifications"]}, name=None)


async def test_request_status_transitions(client, make_member_key, owner_conn):
    allowed = [("QUEUED", "SENDING"), ("SENDING", "QUEUED"), ("SENDING", "ACCEPTED"), ("SENDING", "DONE"),
               ("SENDING", "FAILED"), ("SENDING", "DROPPED_BY_GATE"), ("ACCEPTED", "ANSWERED"),
               ("ACCEPTED", "NO_ANSWER"), ("ACCEPTED", "FAILED"),
               ("SENDING", "EXPIRED_THROTTLED")]        # review round 1 (P-19, 0064)
    forbidden = [("ANSWERED", "QUEUED"), ("FAILED", "ACCEPTED"), ("QUEUED", "ACCEPTED"), ("DONE", "QUEUED"),
                 ("DROPPED_BY_GATE", "SENDING"), ("NO_ANSWER", "ANSWERED"), ("QUEUED", "ANSWERED")]
    async with await _service() as s:
        for old, new in allowed:
            rid = await insert_request(owner_conn, status=old)
            await s.execute(text("UPDATE abdm_requests SET status = :n WHERE id = :i"), {"n": new, "i": rid})
        await s.commit()
        for old, new in forbidden:
            rid = await insert_request(owner_conn, status=old)
            await _raises(s, "UPDATE abdm_requests SET status = :n WHERE id = :i", {"n": new, "i": rid},
                          name=None)
        rid = await insert_request(owner_conn, status="QUEUED")
        # The body, the operation and the facility never change (except the body by a key rotation).
        await _raises(s, "UPDATE abdm_requests SET body_encrypted = :b WHERE id = :i",
                      {"b": protected("{}", "abha")["encrypted"], "i": rid})
        await _raises(s, "UPDATE abdm_requests SET body_sha256 = :b WHERE id = :i", {"b": "1" * 64, "i": rid})
        await _raises(s, "UPDATE abdm_requests SET op = 'CONTEXT_NOTIFY' WHERE id = :i", {"i": rid})
        await _raises(s, "UPDATE abdm_requests SET facility_id = 'IN9999999999' WHERE id = :i", {"i": rid})
        await _raises(s, "UPDATE abdm_requests SET attempts = -1 WHERE id = :i", {"i": rid})
        await _raises(s, "DELETE FROM abdm_requests WHERE id = :i", {"i": rid})
        # A NO_RETRY (OTP) row never carries a body.
        await _raises(owner_conn, "INSERT INTO abdm_requests (op, status, body_encrypted, body_sha256, hmac_key_fp, "
                                  "enc_key_fp) VALUES ('ABHA_LOGIN_OTP', 'SENDING', 'x', :h, 'kf_1', 'kf_1')",
                      {"h": "0" * 64}, name="ck_abdm_requests_no_retry_body")


async def test_dropped_callback_has_no_body(owner_conn):
    await _raises(owner_conn, "INSERT INTO abdm_callbacks (request_id, kind, status, drop_reason, bearer_present, "
                              "body_encrypted, body_sha256, hmac_key_fp, enc_key_fp) VALUES ('r-1', 'DISCOVER', "
                              "'DROPPED', 'NO_BEARER', false, 'x', :h, 'kf_1', 'kf_1')", {"h": "0" * 64},
                  name="ck_abdm_callbacks_dropped")
    await _raises(owner_conn, "INSERT INTO abdm_callbacks (request_id, kind, status, bearer_present) VALUES "
                              "('r-2', 'DISCOVER', 'PENDING', true)", name="ck_abdm_callbacks_dropped")
    await _raises(owner_conn, "INSERT INTO abdm_callbacks (request_id, kind, status, bearer_present) VALUES "
                              "('r-3', 'DISCOVER', 'DROPPED', false)", name="ck_abdm_callbacks_dropped")
    await insert_callback(owner_conn, status="DROPPED", body=None, drop_reason="FOREIGN_FACILITY")
    # One ACCEPTED row per callback REQUEST-ID; dropped ones never use the id up (review round 1, P-12 — changed
    # deliberately: two drops with one id are allowed, and an accepted callback after them).
    for _ in range(2):
        await owner_conn.execute(text("INSERT INTO abdm_callbacks (request_id, kind, status, drop_reason, "
                                      "bearer_present) VALUES ('dup-1', 'DISCOVER', 'DROPPED', 'NO_BEARER', false)"))
    await insert_callback(owner_conn, request_id="dup-1", kind="DISCOVER")
    await _raises(owner_conn, "INSERT INTO abdm_callbacks (request_id, kind, status, bearer_present, body_encrypted, "
                              "body_sha256, hmac_key_fp, enc_key_fp) SELECT request_id, kind, status, bearer_present, "
                              "body_encrypted, body_sha256, hmac_key_fp, enc_key_fp FROM abdm_callbacks WHERE "
                              "request_id = 'dup-1' AND status = 'PENDING'", name="uq_abdm_callbacks_request_id_live")
    # A processed callback stays processed; a dropped one never comes back.
    done = await insert_callback(owner_conn, status="PENDING")
    async with await _service() as s:
        await s.execute(text("UPDATE abdm_callbacks SET status = 'DONE', processed_at = now() WHERE id = :i"),
                        {"i": done})
        await s.commit()
        await _raises(s, "UPDATE abdm_callbacks SET status = 'PENDING' WHERE id = :i", {"i": done})
        await _raises(s, "UPDATE abdm_callbacks SET kind = 'DISCOVER' WHERE id = :i", {"i": done})
        await _raises(s, "DELETE FROM abdm_callbacks WHERE id = :i", {"i": done})


async def test_agreement_evidence_per_channel(client, make_member_key, owner_conn):
    w, order_id, report_id = await _order_with_report(client, make_member_key, owner_conn, "+919812306011")
    ids = await _append_only_rows(owner_conn, order_id, w.near.member_id, report_id)
    from tests.test_patient_links import open_order
    await open_order(client, "+919812306011")
    link, session = (await owner_conn.execute(text("SELECT link_id, id FROM patient_sessions WHERE order_id = :o"),
                                              {"o": order_id})).one()
    key_id = (await owner_conn.execute(text("SELECT id FROM api_keys LIMIT 1"))).scalar_one()
    callback = await insert_callback(owner_conn, kind="LINK_CONFIRM", status="DONE")
    # Plan 06 review round 3 (security M-2): an ABHA_HOLDER_OTP answer cites a verification made through the PATIENT's
    # own route — the seeded verification above is a sender's, so the holder's row cites this one.
    holder_v = uuid.uuid4()
    await owner_conn.execute(text(
        "INSERT INTO abha_verifications (id, order_id, method, abha_address_digest, abha_address_encrypted, "
        "abha_address_mask, patient_session_id, hmac_key_fp, enc_key_fp) SELECT :id, order_id, method, "
        "abha_address_digest, abha_address_encrypted, abha_address_mask, :s, hmac_key_fp, enc_key_fp FROM "
        "abha_verifications WHERE id = :src"), {"id": holder_v, "s": session, "src": ids["abha_verifications"]})
    # Plan 06 review round 2 (Q-1): a PHR-app link names its own question version (ck_abha_agreements_question).
    insert = ("INSERT INTO abha_agreements (order_id, decision, channel, patient_link_id, patient_session_id, "
              "api_key_id, declared_actor, abha_verification_id, callback_id, question_version) VALUES (:o, 'AGREED', "
              ":c, :l, :s, :k, :a, :v, :cb, :q)")
    none = {"l": None, "s": None, "k": None, "a": None, "v": None, "cb": None}
    good = [("ORDER_PHONE_LINK", {"l": link, "s": session}), ("FAMILY_APP", {"k": key_id, "a": "acct-holder-7"}),
            ("ABHA_HOLDER_OTP", {"v": holder_v}), ("ABDM_PHR_LINK", {"cb": callback})]
    for channel, ev in good:
        await owner_conn.execute(text(insert), {**none, **ev, "o": order_id, "c": channel,
                                                "q": _version(channel)})
    bad = [("ORDER_PHONE_LINK", {"k": key_id}),                                   # the carry-forward tightening
           ("ORDER_PHONE_LINK", {"l": link, "s": session, "k": key_id}),
           ("ORDER_PHONE_LINK", {"l": link, "s": session, "v": ids["abha_verifications"]}),
           ("FAMILY_APP", {"k": key_id, "a": "x", "cb": callback}),
           ("ABHA_HOLDER_OTP", {}), ("ABHA_HOLDER_OTP", {"l": link, "s": session}),
           ("ABHA_HOLDER_OTP", {"v": holder_v, "k": key_id, "a": "x"}),
           ("ABDM_PHR_LINK", {}), ("ABDM_PHR_LINK", {"cb": callback, "v": ids["abha_verifications"]})]
    for channel, ev in bad:
        await _raises(owner_conn, insert, {**none, **ev, "o": order_id, "c": channel,
                                           "q": _version(channel)},
                      name="ck_abha_agreements_evidence")


def _version(channel: str) -> str:
    """Round 2 (Q-1) / round 3 (spec M-1): each channel's own question version."""
    return {"ABDM_PHR_LINK": "ABDM_PHR_LINK_1", "FAMILY_APP": "FAMILY_APP_UNSPECIFIED"}.get(channel, "ABHA_Q1")


async def test_lab_profile_lab_only_and_hip_name_shape(make_member_key, owner_conn):
    lab = await make_member_key("LAB", "Profile Lab – TEST ONLY")
    lab2 = await make_member_key("LAB", "Profile Lab Two – TEST ONLY")
    app = await make_member_key("APP", "Profile App – TEST ONLY")
    insert = "INSERT INTO lab_abdm_profiles (lab_member_id, hip_name) VALUES (:m, :n)"
    await _raises(owner_conn, insert, {"m": app.member_id, "n": "App NET"}, name="LAB")
    await _raises(owner_conn, insert, {"m": lab.member_id, "n": "Lab-One NET"}, name="ck_lab_abdm_profiles_hip_name")
    await _raises(owner_conn, insert, {"m": lab.member_id, "n": "A" * 16}, name=None)
    await owner_conn.execute(text(insert), {"m": lab.member_id, "n": "LabA NET"})
    await _raises(owner_conn, insert, {"m": lab2.member_id, "n": "LabA NET"}, name="uq_lab_abdm_profiles_hip_name")
    await owner_conn.execute(text(insert), {"m": lab2.member_id, "n": "LabB NET"})
    async with await _service() as s:
        await _raises(s, "UPDATE lab_abdm_profiles SET lab_member_id = :o WHERE lab_member_id = :m",
                      {"o": lab2.member_id, "m": lab.member_id})
        await _raises(s, "DELETE FROM lab_abdm_profiles WHERE lab_member_id = :m", {"m": lab.member_id})
        await _raises(s, "UPDATE lab_abdm_profiles SET dpa_reference = :r WHERE lab_member_id = :m",
                      {"r": "x" * 65, "m": lab.member_id})


async def test_abha_address_all_or_none(client, make_member_key, owner_conn):
    _w, order_id, _report_id = await _order_with_report(client, make_member_key, owner_conn, "+919812306021")
    a = protected(ABHA_ADDRESS, "abha_address")
    await _raises(owner_conn, "UPDATE orders SET abha_address_digest = :d WHERE id = :o", {"d": a["digest"],
                                                                                          "o": order_id},
                  name="ck_orders_abha_address_complete")
    await owner_conn.execute(text("UPDATE orders SET abha_address_digest = :d, abha_address_encrypted = :e, "
                                  "abha_address_mask = 'm*********@sbx' WHERE id = :o"),
                             {"d": a["digest"], "e": a["encrypted"], "o": order_id})
    await _raises(owner_conn, "UPDATE patients SET abha_address_mask = 'x' WHERE id = (SELECT patient_id FROM orders "
                              "WHERE id = :o)", {"o": order_id}, name="ck_patients_abha_address_complete")
    # The report gains the signing pathologist and a conclusion: name and registration together.
    await _raises(owner_conn, "UPDATE order_reports SET interpreter_name = 'Dr Path' WHERE order_id = :o",
                  {"o": order_id}, name="ck_order_reports_interpreter")


async def test_rotation_covers_new_protected_columns(client, make_member_key, owner_conn, monkeypatch):
    from app.security.rotation import covered_columns
    from tests.test_rotation import _cli, _new_keys, _register
    for column in [("abdm_requests", "body_encrypted"), ("abdm_callbacks", "body_encrypted"),
                   ("abdm_link_tokens", "token_encrypted"), ("abdm_link_tokens", "abha_address_encrypted"),
                   ("abha_verifications", "abha_address_encrypted"), ("abha_verifications", "abha_encrypted"),
                   ("abha_verification_attempts", "txn_encrypted"), ("abdm_care_contexts", "abha_address_encrypted"),
                   ("abdm_hi_transfers", "push_url_encrypted"), ("abdm_hi_transfers", "hiu_key_encrypted"),
                   ("abdm_consent_artefacts", "raw_encrypted"), ("abdm_patient_refs", "abha_address_encrypted"),
                   ("orders", "abha_address_encrypted"), ("patients", "abha_address_encrypted")]:
        assert column in covered_columns(), column
    w, order_id, report_id = await _order_with_report(client, make_member_key, owner_conn, "+919812306031")
    await _append_only_rows(owner_conn, order_id, w.near.member_id, report_id)
    await insert_request(owner_conn)
    await insert_callback(owner_conn)
    a = protected(ABHA_ADDRESS, "abha_address")
    await owner_conn.execute(text("UPDATE orders SET abha_address_digest = :d, abha_address_encrypted = :e, "
                                  "abha_address_mask = 'm*********@sbx' WHERE id = :o"),
                             {"d": a["digest"], "e": a["encrypted"], "o": order_id})
    await owner_conn.execute(text(
        "INSERT INTO abdm_patient_refs (lab_member_id, abha_address_digest, abha_address_encrypted, hmac_key_fp, "
        "enc_key_fp, reference) VALUES (:l, :d, :e, :hf, :ef, 'RHXPATIENTAAA')"),
        {"l": w.near.member_id, "d": a["digest"], "e": a["encrypted"], "hf": a["hf"], "ef": a["ef"]})
    await owner_conn.execute(text(
        "INSERT INTO abha_verification_attempts (order_id, method, initiated_by, txn_encrypted, hmac_key_fp, enc_key_fp, "
        "expires_at) "
        "VALUES (:o, 'M1_ABHA_NUMBER_OTP', 'PATIENT', :t, :hf, :ef, now() + interval '10 minutes')"),
        {"o": order_id, "t": protected("txn-1", "abha")["encrypted"], "hf": a["hf"], "ef": a["ef"]})
    await owner_conn.execute(text(
        # Review round 2 (security M-10 — changed deliberately): a transfer that is not REFUSED names its artefact; this
        # row only carries protected values for the rotation check, so it is a REFUSED one.
        "INSERT INTO abdm_hi_transfers (transaction_id, consent_id, lab_member_id, date_from, date_to, status, "
        "refuse_code, deadline_at, push_host, push_url_encrypted, hiu_key_encrypted, hmac_key_fp, enc_key_fp) VALUES "
        "('t-rot', 'c-1', :l, now() - interval '1 day', now(), 'REFUSED', 'X', now() + interval '20 minutes', "
        "'hiu.example.in', :u, :k, :hf, :ef)"),
        {"l": w.near.member_id, "u": protected("https://hiu.example.in/push", "abha")["encrypted"],
         "k": protected("key", "abha")["encrypted"], "hf": a["hf"], "ef": a["ef"]})
    keys = _register(_new_keys())
    rotated = _cli("rotate-pii-keys", **keys)
    assert rotated.returncode == 0, rotated.stdout[-1500:] + rotated.stderr[-1500:]
    after = _cli("rotate-pii-keys", "--verify", **keys)
    assert after.returncode == 0, after.stdout
    from app.config import get_settings
    from app.security import crypto
    settings = get_settings()
    monkeypatch.setattr(settings, "PII_HMAC_KEY", keys["PII_HMAC_KEY"])
    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY", keys["PII_ENCRYPTION_KEY"])
    monkeypatch.setattr(settings, "PII_HMAC_KEY_PREVIOUS", None)
    monkeypatch.setattr(settings, "PII_ENCRYPTION_KEY_PREVIOUS", None)
    assert crypto.decrypt((await owner_conn.execute(text(
        "SELECT abha_address_encrypted FROM abha_verifications"))).scalar_one()) == ABHA_ADDRESS
    assert (await owner_conn.execute(text("SELECT abha_address_digest FROM abdm_link_tokens"))).scalar_one() == \
        crypto.lookup_digest(ABHA_ADDRESS, purpose="abha_address")
    for table, column in covered_columns():
        if table.startswith(("abdm_", "abha_")) or column == "abha_address_encrypted":
            for value in (await owner_conn.execute(text(f"SELECT {column} FROM {table} WHERE {column} IS NOT NULL"))
                          ).scalars():
                assert crypto.decrypt(value) is not None, (table, column)


async def test_trigger_functions_fix_search_path(owner_conn):
    rows = (await owner_conn.execute(text(
        "SELECT DISTINCT p.proname, p.proconfig FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
        "JOIN pg_proc p ON p.oid = t.tgfoid WHERE NOT t.tgisinternal AND (c.relname LIKE 'abdm\\_%' OR "
        "c.relname LIKE 'abha\\_verification%' OR c.relname = 'lab_abdm_profiles')"))).all()
    assert len(rows) >= 8
    for name, config in rows:
        if name == "append_only_guard":
            continue        # plan 01's shared guard reads no table
        assert config and "search_path=pg_catalog, public, pg_temp" in config, name


@pytest.mark.parametrize("value", ["M1_ABHA_NUMBER_OTP", "M1_ABHA_ADDRESS_OTP", "DISCOVERY_LINK"])
async def test_verification_evidence_per_method(client, make_member_key, owner_conn, value):
    _w, order_id, _r = await _order_with_report(client, make_member_key, owner_conn, "+919812306041")
    a = protected(ABHA_ADDRESS, "abha_address")
    key_id = (await owner_conn.execute(text("SELECT id FROM api_keys LIMIT 1"))).scalar_one()
    callback = await insert_callback(owner_conn, kind="LINK_CONFIRM", status="DONE")
    insert = ("INSERT INTO abha_verifications (order_id, method, abha_address_digest, abha_address_encrypted, "
              "abha_address_mask, api_key_id, declared_actor, callback_id, hmac_key_fp, enc_key_fp) VALUES "
              "(:o, :m, :d, :e, 'm*********@sbx', :k, :a, :cb, :hf, :ef)")
    base = {"o": order_id, "m": value, "d": a["digest"], "e": a["encrypted"], "hf": a["hf"], "ef": a["ef"]}
    if value == "DISCOVERY_LINK":
        await owner_conn.execute(text(insert), {**base, "k": None, "a": None, "cb": callback})
        await _raises(owner_conn, insert, {**base, "k": key_id, "a": "x", "cb": None},
                      name="ck_abha_verifications_evidence")
    else:
        await owner_conn.execute(text(insert), {**base, "k": key_id, "a": "desk-1", "cb": None})
        await _raises(owner_conn, insert, {**base, "k": None, "a": None, "cb": callback},
                      name="ck_abha_verifications_evidence")
