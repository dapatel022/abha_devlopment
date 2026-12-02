"""Shared helpers for plan 07 tests (money)."""

from __future__ import annotations

import hashlib
import itertools
from datetime import date, datetime, timedelta

from sqlalchemy import text

from tests.catalogue_helpers import make_lab_receivable
from tests.results_helpers import H, add_report, at_sample

__all__ = ["approved_lab", "completed_order", "price_list", "sweep"]

_versions = itertools.count(1)
ALL_TESTS = ("CBC", "HBA1C", "LIPID")


async def approved_lab(make_member_key, owner_conn, *, state: str = "KA", name: str = "Billing Lab – TEST ONLY",
                       verified_at_sql: str = "now()"):
    """A receivable LAB approved by the operator (``verified_at`` set — billing starts in that India month, P7-27)."""
    lab = await make_member_key("LAB", name)
    await make_lab_receivable(owner_conn, lab.member_id)
    await owner_conn.execute(text(f"UPDATE members SET state = :s, verified_at = {verified_at_sql} WHERE id = :i"),
                             {"s": state, "i": lab.member_id})
    return lab


async def completed_order(client, make_member_key, owner_conn, *, world=None, phone="+919812300401", **kw):
    """An order placed by the clinic at the NEAR lab, sampled and fully reported → COMPLETED. Returns (world, order id).
    With ``world`` given, a further order in the same world."""
    if world is None:
        w, order_id = await at_sample(client, make_member_key, owner_conn, phone=phone, **kw)
    else:
        from tests.orders_helpers import body, key_headers, place
        w = world
        o = await place(client, key_headers(w.clinic), {**body(w.doctor_id, "PATIENT_CHOSE_IN_CLINIC", w.near,
                                                               phone=phone), **kw})
        order_id = o["id"]
        for step in ("accept", "sample-collected"):
            r = await client.post(f"/api/v1/lab/orders/{order_id}/{step}", headers=H(w.near))
            assert r.status_code == 200, r.text
    await add_report(client, H(w.near), order_id, ALL_TESTS)
    return w, order_id


async def price_list(conn, *, effective_from: date | None = None, standard: int = 0, api: int = 0,
                     order_completed: int = 0, fee_enabled: bool | None = None, gst_rate_bp: int = 1800,
                     sac_code: str = "998319") -> int:
    """Insert a price-list version DIRECTLY (owner connection) — the loader refuses past months; tests need them.
    ``effective_from`` defaults to the current India month (database clock). Returns the version."""
    enabled = order_completed > 0 if fee_enabled is None else fee_enabled
    version = (await conn.execute(text("SELECT coalesce(max(version), 0) + 1 FROM billing_price_lists"))).scalar_one()
    sha = hashlib.sha256(f"test-price-list-{next(_versions)}-{version}".encode()).hexdigest()
    await conn.execute(text(
        "INSERT INTO billing_price_lists (version, effective_from, standard_monthly_paise, api_monthly_paise, "
        "order_completed_paise, abha_report_paise, api_order_paise, per_order_fee_enabled, gst_rate_bp, sac_code, "
        "source_note, content_sha256, loaded_by_actor_type, loaded_by) VALUES (:v, coalesce(:ef, india_month(now())), "
        ":std, :api, :oc, 0, 0, :fee, :gst, :sac, 'test', :sha, 'CLI', 'ops:test')"),
        {"v": version, "ef": effective_from, "std": standard, "api": api, "oc": order_completed, "fee": enabled,
         "gst": gst_rate_bp, "sac": sac_code, "sha": sha})
    return version


async def sweep(**kw) -> dict:
    """Run the usage sweep in its own session and commit (as the worker does)."""
    from app.billing import usage
    from app.db import SessionLocal
    async with SessionLocal() as s:
        counts = await usage.sweep_usage(s, **kw)
        await s.commit()
        return counts


async def current_india_month(conn) -> date:
    return (await conn.execute(text("SELECT india_month(now())"))).scalar_one()


#: The supplier details and fee switch most money tests run with (a registered network in Karnataka).
NETWORK = {"NETWORK_LEGAL_NAME": "Order Network – TEST", "NETWORK_GSTIN": "29AAACN1234Q1Z6", "NETWORK_STATE": "KA",
           "NETWORK_ADDRESS": "1 Test Road, Bengaluru 560034", "BILLING_PER_ORDER_FEE_ALLOWED": True}


def set_network(monkeypatch):
    from app.config import get_settings
    from app.india import IndianState
    s = get_settings()
    for name, value in NETWORK.items():
        monkeypatch.setattr(s, name, IndianState(value) if name == "NETWORK_STATE" else value)
    return s


async def published_reports(owner_conn, lab_id, rows: list[tuple[str, datetime]], *, hfr_id: str | None = None):
    """Plan 07 Task 8: ABHA publications for DHIS tests. Orders with the given ABHA digests (one per digest) and one
    report per publication are written by SQL (as the neutrality test does), then each is recorded through
    ``results.abha.record_publication`` — plan 06's own fact (review round 1, K-6) — and the billing sweep turns them
    into ledger rows."""
    import uuid as _uuid

    from app.db import SessionLocal
    from app.results import abha
    if hfr_id is not None:
        await owner_conn.execute(text("UPDATE members SET hfr_id = :h WHERE id = :l"), {"h": hfr_id, "l": lab_id})
    clinic = (await owner_conn.execute(text(
        "INSERT INTO members (kind, legal_name, verification_status) VALUES ('CLINIC', 'DHIS Clinic – TEST ONLY', "
        "'APPROVED') RETURNING id"))).scalar_one()
    doctor = (await owner_conn.execute(text(
        "INSERT INTO doctors (member_id, full_name, council, registration_number, verification_status) "
        "VALUES (:m, 'Dr. Test Rao', 'NMC', 'R/1', 'APPROVED') RETURNING id"), {"m": clinic})).scalar_one()
    patient = (await owner_conn.execute(text(
        "INSERT INTO patients (owner_member_id, clinic_member_id, full_name, age_years, sex) VALUES (:m, :m, "
        "'Test Patient', 40, 'FEMALE') RETURNING id"), {"m": clinic})).scalar_one()
    orders: dict[str, tuple] = {}
    versions: dict[str, int] = {}
    publications = []
    for digest, published_at in rows:
        if digest not in orders:
            order_id = (await owner_conn.execute(text(
                "INSERT INTO orders (sender_member_id, sender_kind, clinic_member_id, doctor_id, patient_id, door, "
                "entered_by_actor_type, entered_by, urgency, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, "
                "enc_key_fp, status, choice_mode, patient_name, patient_sex, patient_age_years, abha_digest, "
                "abha_encrypted, abha_mask, abha_checksum_valid) VALUES (:c, 'CLINIC', :c, :d, :p, 'DASHBOARD', "
                "'API_KEY', 'x', 'ROUTINE', 'd', 'e', '******0000', 'kf', 'kf', 'AWAITING_PATIENT_CHOICE', "
                "'PATIENT_CHOSE_IN_CLINIC', 'Test Patient', 'FEMALE', 40, CAST(:a AS varchar), CASE WHEN CAST(:a AS varchar) "
                "IS NULL THEN NULL ELSE 'x' END, CASE WHEN CAST(:a AS varchar) IS NULL THEN NULL ELSE 'XX-XXXX-XXXX-0000' END, "
                "CASE WHEN CAST(:a AS varchar) IS NULL THEN NULL ELSE true END) "
                "RETURNING id"), {"c": clinic, "d": doctor, "p": patient, "a": digest})).scalar_one()
            send_id = (await owner_conn.execute(text(
                "INSERT INTO order_sends (order_id, seq_no, lab_member_id, choice_mode, chosen_by, evidence, "
                "evidence_actor_type, evidence_actor, total_price_paise) VALUES (:o, 1, :l, 'PATIENT_CHOSE_IN_CLINIC', "
                "'PATIENT', 'CLINIC_RECORDED_PATIENT_CHOICE', 'API_KEY', 'x', 100) RETURNING id"),
                {"o": order_id, "l": lab_id})).scalar_one()
            orders[digest] = (order_id, send_id)
        order_id, send_id = orders[digest]
        versions[digest] = versions.get(digest, 0) + 1
        file_id = (await owner_conn.execute(text(
            "INSERT INTO report_files (order_id, lab_member_id, object_key, size_bytes, sha256, data_key_encrypted, "
            "hmac_key_fp, enc_key_fp, uploaded_by_actor_type, uploaded_by) VALUES (:o, :l, :k, 10, :h, 'x', 'kf', "
            "'kf', 'API_KEY', 'x') RETURNING id"),
            {"o": order_id, "l": lab_id, "k": f"report-files/{_uuid.uuid4()}", "h": "0" * 64})).scalar_one()
        report_id = (await owner_conn.execute(text(
            "INSERT INTO order_reports (order_id, send_id, lab_member_id, version, file_id, kind, created_by_actor_type, "
            "created_by, door) VALUES (:o, :s, :l, :v, :f, 'ORIGINAL', 'API_KEY', 'x', 'API') RETURNING id"),
            {"o": order_id, "s": send_id, "l": lab_id, "v": versions[digest], "f": file_id})).scalar_one()
        publications.append((order_id, report_id, published_at))
    for order_id, _send_id in orders.values():        # review round 2 (security M-3): only with the patient's yes
        await agree_abha(owner_conn, order_id, "AGREED")
    # review round 3 (security M-3): a publication lies between its order's creation and now — these orders stand for
    # orders placed before the (back-dated) publications, so the owner dates them so (the guard lifted for this only)
    earliest = min(published_at for _d, published_at in rows)
    await owner_conn.execute(text("ALTER TABLE orders DISABLE TRIGGER USER"))
    try:
        await owner_conn.execute(text("UPDATE orders SET created_at = :t WHERE id = ANY(:ids)"),
                                 {"t": earliest - timedelta(days=1), "ids": [o for o, _s in orders.values()]})
    finally:
        await owner_conn.execute(text("ALTER TABLE orders ENABLE TRIGGER USER"))
    async with SessionLocal() as s:
        for order_id, report_id, published_at in publications:
            assert await abha.record_publication(s, lab_id=lab_id, order_id=order_id, root_report_id=report_id,
                                                 published_at=published_at)
        await s.commit()
    while (await sweep(lab_id=lab_id))["REPORT_PUBLISHED_TO_ABHA"]:
        pass


# =========================================================================== review round 2 helpers


async def approve_at(owner_conn, lab_id, when) -> None:
    """Plan 07 review round 2 (security M-1, NB-028): billing starts ONLY from the lab's APPROVE decision record. Tests
    that need an earlier start write that record dated ``when`` (the owner lifts the audit time stamp for the insert,
    autocommit, as the cleanup lifts the truncate guard) — and set ``verified_at`` to the same time, as
    ``members.service.decide_member`` would."""
    await owner_conn.execute(text("ALTER TABLE audit_events DISABLE TRIGGER trg_audit_events_stamp_time"))
    try:
        await owner_conn.execute(text(
            "INSERT INTO audit_events (actor_type, action, subject_type, subject_id, member_id, detail, occurred_at) "
            "VALUES ('CLI', 'member.verification_decided', 'member', :s, :m, "
            "CAST('{\"decision\": \"APPROVE\", \"evidence_count\": 1}' AS jsonb), :t)"),
            {"s": str(lab_id), "m": lab_id, "t": when})
    finally:
        await owner_conn.execute(text("ALTER TABLE audit_events ENABLE TRIGGER trg_audit_events_stamp_time"))
    await owner_conn.execute(text("UPDATE members SET verified_at = :t WHERE id = :l"), {"t": when, "l": lab_id})


async def stagger_statements(owner_conn, dates: dict) -> None:
    """Test-only: give issued invoices the issue and due dates of a real monthly cycle (``{statement_id: (issued_on,
    due_on)}``) — the database clock cannot move, so invoices issued in one test share one due date otherwise. The
    owner lifts the append-only guard for these updates only (autocommit)."""
    await owner_conn.execute(text("ALTER TABLE statements DISABLE TRIGGER trg_statements_append_only"))
    try:
        for statement_id, (issued_on, due_on) in dates.items():
            await owner_conn.execute(text("UPDATE statements SET issued_on = :i, due_on = :d WHERE id = :s"),
                                     {"i": issued_on, "d": due_on, "s": statement_id})
    finally:
        await owner_conn.execute(text("ALTER TABLE statements ENABLE TRIGGER trg_statements_append_only"))


async def allow_future_months(owner_conn) -> None:
    """Review round 2 (L-5): the database refuses a statement for a month after the current India month. Tests that
    issue a later month (the database clock cannot move) switch that rule off for the TEST database, as the owner —
    the service role cannot (the cleanup's TRUNCATE switches it back on)."""
    await owner_conn.execute(text("INSERT INTO billing_issue_policy (id, future_months_allowed) VALUES (1, true) "
                                  "ON CONFLICT (id) DO UPDATE SET future_months_allowed = true"))


async def agree_abha(owner_conn, order_id, decision: str = "AGREED") -> None:
    """The order's ABHA answer, written directly (a family app's answer: its key and the declared person)."""
    await owner_conn.execute(text(
        "INSERT INTO abha_agreements (order_id, decision, channel, api_key_id, declared_actor, question_version) "
        "VALUES (:o, CAST(:d AS abha_decision), 'FAMILY_APP', (SELECT id FROM api_keys ORDER BY created_at LIMIT 1), "
        "'tester', 'FAMILY_APP_UNSPECIFIED')"),
        {"o": order_id, "d": decision})
