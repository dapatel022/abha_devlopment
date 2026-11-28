"""Plan 03 task 6: NEUTRALITY (design §5, anti-goal 1). "A test asserts that changing a lab's plan, order count or any
member attribute other than location, price and tests offered never changes its position."

How: property-style. For several random seeds, generate many receivable labs around a patient, take the list order
(both sorts), then change EVERY other attribute of the labs — every column of ``members``, related rows (nominations,
keys, staff, evidence, audit/outbox volume as a stand-in for order count until plan 04 adds orders, shortlists, offers
for other tests) — and assert the order never moves. A guard fails when ``members`` gains a column nobody classified
(plan 07's lab plan, for example), and the ORDER BY is checked statically.
"""

from __future__ import annotations

import json
import random
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from tests.catalogue_helpers import load_seed

PATIENT = (12.927111, 77.626605)  # Koramangala seed centroid
CODES = ("CBC", "HBA1C", "LIPID")

#: The ONLY members columns allowed to influence position (design §5: location).
POSITION_INPUTS = {"latitude", "longitude"}
#: Decide presence (design §7.3), never position — tested by test_ineligible_labs_are_absent.
PRESENCE_INPUTS = {"kind", "verification_status", "channel_confirmed_at", "accepting_orders", "suspended_at",
                   "suspension_reason", "reverification_required_at"}
#: The tie-break input: a random UUID given at creation, which nobody chooses or buys.
TIEBREAK = {"id"}
#: Must be NULL on a lab (database check ck_members_app_fields): cannot vary for a lab at all.
APP_ONLY = {"app_kind", "abdm_client_id", "pending_abdm_client_id"}
#: Everything else: varied below and proven NOT to move a lab.
CONTACT = {"contact_channel", "contact_phone_digest", "contact_phone_encrypted", "contact_phone_mask",
           "contact_email_digest", "contact_email_encrypted", "contact_email_mask", "hmac_key_fp", "enc_key_fp"}


def _ts(rng):
    return datetime(2020, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=rng.randrange(0, 200_000_000))


#: column → SQL fragment and a value generator. Each must produce a different, valid value.
MUTATIONS = {
    "legal_name": ("legal_name = :v", lambda rng: f"{rng.choice(['AAA', 'Zzz', '0 First', 'Ω'])} Lab {rng.random()}"),
    "verified_at": ("verified_at = :v", _ts),
    "verified_by": ("verified_by = :v", lambda rng: f"ops:{rng.randrange(10**6)}"),
    "verification_note": ("verification_note = :v", lambda rng: f"note {rng.random()}"),
    "contact_changed_at": ("contact_changed_at = :v", _ts),
    "reverification_fields": ("reverification_fields = CAST(:v AS jsonb)",
                              lambda rng: json.dumps(rng.sample(["legal_name", "pincode", "nabl_number"], 2))),
    "profile_version": ("profile_version = :v", lambda rng: rng.randrange(1, 10_000)),
    "address_line1": ("address_line1 = :v", lambda rng: f"{rng.randrange(1, 999)} Some Road"),
    "address_line2": ("address_line2 = :v", lambda rng: f"Block {rng.randrange(1, 99)}"),
    "city": ("city = :v", lambda rng: rng.choice(["Mumbai", "Agra", "Zirakpur"])),
    "district": ("district = :v", lambda rng: rng.choice(["North", "South", "Zeta"])),
    "state": ("state = :v", lambda rng: rng.choice(["MH", "DL", "TN"])),
    "pincode": ("pincode = :v", lambda rng: str(rng.randrange(110001, 855117))),
    "hfr_id": ("hfr_id = :v", lambda rng: f"IN{rng.randrange(10**9, 10**10)}"),
    # Plan 04A: labs may hold a webhook URL (their own software); where events go never moves a lab.
    "webhook_url": ("webhook_url = :v", lambda rng: f"https://lis{rng.randrange(10**6)}.example.org/hook"),
    "pending_webhook_url": ("pending_webhook_url = :v", lambda rng: f"https://new{rng.randrange(10**6)}.example.org/h"),
    # Plan 04A round 1 (I1): held HFR id / NABL number / address line 2 waiting for the operator never move a lab.
    "pending_changes": ("pending_changes = CAST(:v AS jsonb)", lambda rng: json.dumps(
        {"nabl_number": f"MC-{rng.randrange(10**5)}", "hfr_id": f"IN{rng.randrange(10**9, 10**10)}"})),
    "ce_registration_number": ("ce_registration_number = :v", lambda rng: f"CE/{rng.randrange(10**6)}"),
    "ce_registration_state": ("ce_registration_state = :v", lambda rng: rng.choice(["KA", "MH", "UP"])),
    "opening_hours": ("opening_hours = CAST(:v AS jsonb)", lambda rng: json.dumps(
        [{"day": rng.choice(["MON", "SUN"]), "opens": "00:00", "closes": "23:59"}])),
    "nabl_number": ("nabl_number = :v", lambda rng: f"MC-{rng.randrange(10**5)}"),
    # "Accredited" is SHOWN (only from the operator's check) but must never move a lab.
    "nabl_verified_at": ("nabl_verified_at = :v", _ts),
    "accepting_orders_changed_at": ("accepting_orders_changed_at = :v", _ts),
    # Plan 04A round 2: a clinic's own visibility setting for its doctors never moves a lab.
    "doctors_see_all_clinic_orders": ("doctors_see_all_clinic_orders = :v", lambda rng: rng.choice([True, False])),
    "created_at": ("created_at = :v", _ts),  # joining first (or last) buys nothing
    "updated_at": ("updated_at = :v", _ts),
}


def _contact(rng):
    return {"digest": uuid.UUID(int=rng.getrandbits(128)).hex * 2, "mask": f"XXXXXX{rng.randrange(1000, 9999)}"}


async def _members_columns(owner_conn) -> set[str]:
    return set((await owner_conn.execute(text(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'members'"
    ))).scalars())


async def test_members_columns_are_all_classified(owner_conn):
    """A new members column (e.g. plan 07's plan) fails here until someone decides — and proves — it cannot move a
    lab in the list."""
    classified = (POSITION_INPUTS | PRESENCE_INPUTS | TIEBREAK | APP_ONLY | CONTACT | set(MUTATIONS)
                  | {"nominated_by_member_id"})
    assert await _members_columns(owner_conn) == classified


# ---------------------------------------------------------------- generated labs


async def _generate(owner_conn, rng: random.Random, n: int) -> list[uuid.UUID]:
    tests = dict((await owner_conn.execute(text(
        "SELECT code, id FROM catalogue_tests WHERE code IN ('CBC','HBA1C','LIPID','TSH','VITD')"))).all())
    ids = []
    for i in range(n):
        lat = PATIENT[0] + rng.uniform(-0.15, 0.15)
        lon = PATIENT[1] + rng.uniform(-0.15, 0.15)
        # A tie group: labs sharing a location and a price exactly, so the tie-break decides (review round 1: every
        # round mutates EVERY lab of this group).
        if i % 5 == 3:
            lat, lon = PATIENT[0] + 0.01, PATIENT[1] + 0.01
        lab_id = (await owner_conn.execute(text(
            "INSERT INTO members (kind, legal_name, verification_status, channel_confirmed_at, accepting_orders, "
            "latitude, longitude, address_line1, city, state, pincode, ce_registration_number, ce_registration_state, "
            "opening_hours) VALUES ('LAB', :name, 'APPROVED', now(), true, :lat, :lon, '1 Road', 'Bengaluru', 'KA', "
            "'560034', 'CE/1', 'KA', CAST(:hours AS jsonb)) RETURNING id"),
            {"name": f"Generated {i} – TEST ONLY", "lat": round(lat, 6), "lon": round(lon, 6),
             "hours": json.dumps([{"day": "MON", "opens": "08:00", "closes": "20:00"}])})).scalar_one()
        ids.append(lab_id)
        offered = list(CODES) if (i % 5 == 3 or rng.random() < 0.85) else rng.sample(CODES, 2)  # some lack a test
        for code in offered:
            paise = 50_000 if i % 5 == 3 else rng.randrange(10_000, 200_000, 500)
            await owner_conn.execute(text("INSERT INTO lab_test_offers (lab_member_id, test_id, price_paise) "
                                          "VALUES (:l, :t, :p)"), {"l": lab_id, "t": tests[code], "p": paise})
    return ids


def _tie_group(labs: list[uuid.UUID]) -> list[uuid.UUID]:
    return [lab for i, lab in enumerate(labs) if i % 5 == 3]


async def _order(sort: str, name: str | None = None) -> list[uuid.UUID]:
    from app.catalogue import lab_list as ll
    from app.db import SessionLocal
    async with SessionLocal() as s:
        tests = await ll.resolve_codes(s, list(CODES))
        query = ll.ListQuery(test_ids=tuple(t.id for t in tests), codes=CODES, latitude=PATIENT[0],
                             longitude=PATIENT[1], sort=sort, radius_km=25.0, limit=50, offset=0, name=name)
        items, total = await ll.run(s, query)
        assert total == len(items)
        return [i["lab_id"] for i in items]


async def _orders() -> dict[str, list[uuid.UUID]]:
    return {"distance": await _order("distance"), "price": await _order("price")}


@pytest.mark.parametrize("seed", [11, 23, 37])
async def test_neutrality_property_members_columns(owner_conn, seed):
    await load_seed()
    rng = random.Random(seed)
    labs = await _generate(owner_conn, rng, 40)
    ties = _tie_group(labs)
    baseline = await _orders()
    assert len(baseline["distance"]) >= 25 and sorted(baseline["distance"]) == sorted(baseline["price"])
    assert set(ties) <= set(baseline["distance"]) and len(ties) == 8
    for column, (assignment, value) in MUTATIONS.items():
        for lab_id in {*ties, *rng.sample(labs, 12)}:  # the whole tie group, every round
            await owner_conn.execute(text(f"UPDATE members SET {assignment} WHERE id = :id"),
                                     {"v": value(rng), "id": lab_id})
        assert await _orders() == baseline, f"changing {column} moved a lab"
    for lab_id in rng.sample(labs, 12):
        c = _contact(rng)
        await owner_conn.execute(text(
            "UPDATE members SET contact_channel = 'SMS', contact_phone_digest = :d, contact_phone_encrypted = 'x', "
            "contact_phone_mask = :m, hmac_key_fp = 'fp1', enc_key_fp = 'fp2' WHERE id = :id"),
            {"d": c["digest"], "m": c["mask"], "id": lab_id})
    assert await _orders() == baseline, "changing the contact moved a lab"
    # Who nominated a lab (members.nominated_by_member_id): another lab, or a clinic.
    clinic = (await owner_conn.execute(text(
        "INSERT INTO members (kind, legal_name) VALUES ('CLINIC', 'Nominating Clinic – TEST ONLY') RETURNING id"
    ))).scalar_one()
    for lab_id in rng.sample(labs, 15):
        await owner_conn.execute(text("UPDATE members SET nominated_by_member_id = :n WHERE id = :id"),
                                 {"n": rng.choice([clinic, labs[0]]), "id": lab_id})
    assert await _orders() == baseline, "who nominated a lab moved it"


async def test_neutrality_property_related_rows(owner_conn):
    from app.audit.service import AuditService
    from app.auth.models import generate_api_key
    from app.db import SessionLocal
    await load_seed()
    rng = random.Random(5)
    labs = await _generate(owner_conn, rng, 30)
    baseline = await _orders()
    chosen = rng.sample(labs, 10)
    clinic = (await owner_conn.execute(text(
        "INSERT INTO members (kind, legal_name, verification_status) VALUES ('CLINIC', 'Clinic – TEST ONLY', "
        "'APPROVED') RETURNING id"))).scalar_one()
    doctor = (await owner_conn.execute(text(
        "INSERT INTO doctors (member_id, full_name, council, registration_number, verification_status) "
        "VALUES (:m, 'Dr. Test Rao', 'NMC', 'R/1', 'APPROVED') RETURNING id"), {"m": clinic})).scalar_one()
    for lab_id in chosen:
        # nominations recorded on invites (member_invites.nominated_by_member_id)
        await owner_conn.execute(text(
            "INSERT INTO member_invites (purpose, member_id, token_hash, channel, destination_digest, "
            "destination_encrypted, destination_mask, hmac_key_fp, enc_key_fp, invited_by_actor_type, expires_at, "
            "nominated_by_member_id) VALUES ('MEMBER_JOIN', :l, :h, 'SMS', :h, 'x', 'XXXXXX0000', 'fp', 'fp', "
            "'API_KEY', now() + interval '1 day', :n)"), {"l": lab_id, "h": uuid.uuid4().hex * 2, "n": clinic})
        # many API keys, staff, evidence
        for _ in range(rng.randrange(1, 6)):
            _raw, prefix, digest = generate_api_key()
            await owner_conn.execute(text("INSERT INTO api_keys (role, member_id, name, key_prefix, key_hash) "
                                          "VALUES ('MEMBER', :m, 'k', :p, :h)"), {"m": lab_id, "p": prefix, "h": digest})
        await owner_conn.execute(text(
            "INSERT INTO member_evidence (member_id, kind, document_name, content_type, size_bytes, source, "
            "added_by_actor_type, added_by) VALUES (:m, 'NABL_CERTIFICATE', 'cert.pdf', 'application/pdf', 1, "
            "'MEMBER', 'API_KEY', 'x')"), {"m": lab_id})
        # offers for tests NOT asked for, at extreme prices, with lab codes and old timestamps
        for code in ("TSH", "VITD"):
            await owner_conn.execute(text(
                "INSERT INTO lab_test_offers (lab_member_id, test_id, price_paise, lab_code, created_at, updated_at) "
                "SELECT :l, id, :p, :c, now() - interval '900 days', now() - interval '900 days' "
                "FROM catalogue_tests WHERE code = :code"),
                {"l": lab_id, "p": rng.choice([1, 10_000_000]), "c": f"X{rng.randrange(10**6)}", "code": code})
        # the doctor's shortlist (marks only)
        await owner_conn.execute(text(
            "INSERT INTO doctor_lab_shortlist (clinic_member_id, doctor_id, lab_member_id, added_by_actor_type, "
            "added_by) VALUES (:c, :d, :l, 'API_KEY', 'x')"), {"c": clinic, "d": doctor, "l": lab_id})
    # Plan 04A: real ORDERS — many for a few labs (sent, accepted, completed, declined sends), none for the rest.
    patient = (await owner_conn.execute(text(
        "INSERT INTO patients (owner_member_id, clinic_member_id, full_name, age_years, sex) "
        "VALUES (:m, :m, 'Test Patient', 40, 'FEMALE') "
        "RETURNING id"), {"m": clinic})).scalar_one()
    for lab_id in chosen[:3]:
        for n in range(rng.randrange(20, 40)):
            order_id = (await owner_conn.execute(text(
                "INSERT INTO orders (sender_member_id, sender_kind, clinic_member_id, doctor_id, patient_id, door, "
                "entered_by_actor_type, entered_by, urgency, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, "
                "enc_key_fp, status, choice_mode, patient_name, patient_sex, patient_age_years) VALUES (:c, 'CLINIC', "
                ":c, :d, :p, 'API', 'API_KEY', 'x', 'ROUTINE', 'd', 'e', '******0000', 'kf', 'kf', "
                "'AWAITING_PATIENT_CHOICE', 'PATIENT_CHOSE_IN_CLINIC', 'Test Patient', 'FEMALE', 40) RETURNING id"),
                {"c": clinic, "d": doctor, "p": patient})).scalar_one()
            send_id = (await owner_conn.execute(text(
                "INSERT INTO order_sends (order_id, seq_no, lab_member_id, choice_mode, chosen_by, evidence, "
                "evidence_actor_type, evidence_actor, total_price_paise, ended_at, end_reason) VALUES (:o, 1, :l, "
                "'PATIENT_CHOSE_IN_CLINIC', 'PATIENT', 'CLINIC_RECORDED_PATIENT_CHOICE', 'API_KEY', 'x', :t, "
                ":ended, :why) RETURNING id"), {"o": order_id, "l": lab_id, "t": rng.randrange(100, 10**6),
                                                "ended": None if n % 5 else datetime.now(timezone.utc),
                                                "why": None if n % 5 else "DECLINED"})).scalar_one()
            await owner_conn.execute(text(
                "UPDATE orders SET status = 'SENT', chosen_by = 'PATIENT', lab_member_id = :l, current_send_id = :s "
                "WHERE id = :o"), {"l": lab_id, "s": send_id, "o": order_id})
            if n % 2:  # and some of them further along
                await owner_conn.execute(text("UPDATE orders SET status = 'ACCEPTED' WHERE id = :o"), {"o": order_id})
    # Plan 05: many FAMILY orders (a PHR app, no clinic, no doctor) at a few other labs.
    app = (await owner_conn.execute(text(
        "INSERT INTO members (kind, legal_name, verification_status, app_kind) VALUES ('APP', 'Family App – TEST ONLY', "
        "'APPROVED', 'PHR') RETURNING id"))).scalar_one()
    family_patient = (await owner_conn.execute(text(
        "INSERT INTO patients (owner_member_id, family_account_ref, sender_ref, full_name, age_years, sex, "
        "family_relationship) VALUES (:a, 'acct-1', 'm1', 'Family Member', 40, 'FEMALE', 'SELF') RETURNING id"),
        {"a": app})).scalar_one()
    for lab_id in chosen[3:5]:
        for n in range(rng.randrange(20, 40)):
            order_id = (await owner_conn.execute(text(
                "INSERT INTO orders (sender_member_id, sender_kind, patient_id, door, entered_by_actor_type, "
                "entered_by, urgency, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, enc_key_fp, status, "
                "choice_mode, patient_name, patient_sex, patient_age_years, family_account_ref, family_relationship, "
                "patient_is_minor, consent_basis, consent_recorded_at, consent_text_version) VALUES (:a, 'APP', :p, "
                "'API', 'API_KEY', 'acct-holder', 'ROUTINE', 'd', 'e', '******0000', 'kf', 'kf', "
                "'AWAITING_PATIENT_CHOICE', 'ASK_PATIENT', 'Family Member', 'FEMALE', 40, 'acct-1', 'SELF', false, "
                "'SELF', now(), 'v1') RETURNING id"), {"a": app, "p": family_patient})).scalar_one()
            send_id = (await owner_conn.execute(text(
                "INSERT INTO order_sends (order_id, seq_no, lab_member_id, choice_mode, chosen_by, evidence, "
                "evidence_actor_type, evidence_actor, total_price_paise) VALUES (:o, 1, :l, 'ASK_PATIENT', 'PATIENT', "
                "'APP_RECORDED_PATIENT_CHOICE', 'API_KEY', 'acct-holder', :t) RETURNING id"),
                {"o": order_id, "l": lab_id, "t": rng.randrange(100, 10**6)})).scalar_one()
            await owner_conn.execute(text(
                "UPDATE orders SET status = 'SENT', chosen_by = 'PATIENT', lab_member_id = :l, current_send_id = :s "
                "WHERE id = :o"), {"l": lab_id, "s": send_id, "o": order_id})
            if n % 2:
                await owner_conn.execute(text("UPDATE orders SET status = 'ACCEPTED' WHERE id = :o"), {"o": order_id})
    # Plan 04B: RESULTS for a few labs — reports (critical ones too), corrections, unacknowledged critical alerts. How
    # often a lab reports critical results, or how fast, must never move it in the list.
    for lab_id in chosen[:2]:
        for order_id, send_id in (await owner_conn.execute(text(
                "SELECT id, current_send_id FROM orders WHERE lab_member_id = :l LIMIT 5"), {"l": lab_id})).all():
            file_id = (await owner_conn.execute(text(
                "INSERT INTO report_files (order_id, lab_member_id, object_key, size_bytes, sha256, data_key_encrypted, "
                "hmac_key_fp, enc_key_fp, uploaded_by_actor_type, uploaded_by) VALUES (:o, :l, :k, 10, :h, 'x', 'kf', "
                "'kf', 'API_KEY', 'x') RETURNING id"),
                {"o": order_id, "l": lab_id, "k": f"report-files/{uuid.uuid4()}", "h": "0" * 64})).scalar_one()
            report_id = (await owner_conn.execute(text(
                "INSERT INTO order_reports (order_id, send_id, lab_member_id, version, file_id, kind, critical_ticked, "
                "critical, created_by_actor_type, created_by, door) VALUES (:o, :s, :l, 1, :f, 'ORIGINAL', true, true, "
                "'API_KEY', 'x', 'API') RETURNING id"), {"o": order_id, "s": send_id, "l": lab_id, "f": file_id})
            ).scalar_one()
            await owner_conn.execute(text("INSERT INTO critical_alerts (order_id, report_id, escalate_due_at, doctor_id) "
                                          "VALUES (:o, :r, now(), :d)"), {"o": order_id, "r": report_id, "d": doctor})
    # "order count" stand-in until plan 04 adds orders: heavy audit and outbox activity for a few labs.
    async with SessionLocal() as s:
        for lab_id in chosen[:3]:
            for _ in range(40):
                await AuditService(s).record(actor_key_id=None, actor_type="CLI", actor_user_id="ops:test",
                                             action="member.unsuspended", subject_type="member",
                                             subject_id=str(lab_id), member_id=lab_id, detail={})
        await s.commit()
    await owner_conn.execute(text("UPDATE lab_test_offers SET id = gen_random_uuid() WHERE lab_member_id = ANY(:ids)"),
                             {"ids": chosen})
    # lab codes and timestamps on the REQUESTED offers
    await owner_conn.execute(text(
        "UPDATE lab_test_offers SET lab_code = 'L' || substr(md5(random()::text), 1, 8), "
        "created_at = now() - interval '5 years', updated_at = now() WHERE lab_member_id = ANY(:ids)"),
        {"ids": chosen})
    # Plan 07 (P7-21): MONEY — plans, the usage ledger, a huge invoice, payments, credit notes, reminders, a GSTIN.
    # What a lab pays, owes or is billed for must never move it in the list.
    await _billing_rows(owner_conn, rng, chosen)
    # Plan 05 carry-forward: held texts for the orders' phone, by several senders.
    from app.security import contacts
    held = contacts.protect_phone("+919812300999")
    hf, ef = contacts.current_fingerprints()
    for sender in (clinic, app):
        await owner_conn.execute(text(
            "INSERT INTO phone_text_holds (sender_member_id, phone_digest, phone_encrypted, phone_mask, hmac_key_fp, "
            "enc_key_fp, held_on, held_count) VALUES (:s, :d, :e, :m, :h, :f, current_date - 1, 25)"),
            {"s": sender, "d": held.digest, "e": held.encrypted, "m": held.mask, "h": hf, "f": ef})
    assert await _orders() == baseline


async def _billing_rows(owner_conn, rng: random.Random, chosen: list[uuid.UUID]) -> None:
    """Plan 07 obligation (carry-forward): lab plan and usage-ledger rows in the related-rows test."""
    month = (await owner_conn.execute(text("SELECT india_month(now())"))).scalar_one()
    for i, lab_id in enumerate(chosen):
        await owner_conn.execute(text(
            "INSERT INTO lab_billing_accounts (lab_member_id, billing_start_month, gstin) VALUES (:l, :m, :g)"),
            {"l": lab_id, "m": month, "g": "29ABCDE1234F1ZW" if i % 2 else None})
        await owner_conn.execute(text(
            "INSERT INTO lab_plan_assignments (lab_member_id, plan, effective_from, trial_until, reason, "
            "assigned_by_actor_type, assigned_by) VALUES (:l, CAST(:p AS lab_plan), :m, :t, 'neutrality', 'CLI', "
            "'ops:test')"), {"l": lab_id, "p": ("API", "STANDARD", "FREE")[i % 3], "m": month,
                             "t": month if i % 2 else None})
    for lab_id in chosen[:3]:          # 50 ledger rows each, on the lab's own orders
        written = 0
        for order_id, send_id in (await owner_conn.execute(text(
                "SELECT id, current_send_id FROM orders WHERE lab_member_id = :l"), {"l": lab_id})).all():
            for kind, extra in (("ORDER_COMPLETED", {}), ("API_ORDER_RECEIVED", {"send_id": send_id})):
                if written >= 50:
                    break
                await owner_conn.execute(text(
                    "INSERT INTO usage_events (lab_member_id, usage_type, order_id, occurred_at, send_id) VALUES "
                    "(:l, CAST(:k AS usage_type), :o, now() - make_interval(days => :d), :s)"),
                    {"l": lab_id, "k": kind, "o": order_id, "d": rng.randrange(0, 20), "s": extra.get("send_id")})
                written += 1
    rich = chosen[0]
    # Plan 07 review round 1 (K-4): numbers come from their counters, and a statement's lines are written in the
    # transaction that issues it — as the code does.
    from tests.conftest import _owner_engine
    engine = _owner_engine()
    async with engine.begin() as conn:
        for series in ("NW", "NWC"):
            await conn.execute(text("INSERT INTO document_counters (series, financial_year, next_no, kind) VALUES "
                                    "(:s, '2026-27', 1, :k) ON CONFLICT DO NOTHING"),
                               {"s": series, "k": "CREDIT_NOTE" if series == "NWC" else "INVOICE"})
            await conn.execute(text("UPDATE document_counters SET next_no = next_no + 1 WHERE series = :s AND "
                                    "financial_year = '2026-27'"), {"s": series})
        number = (await conn.execute(text("SELECT next_no - 1 FROM document_counters WHERE series = 'NW' AND "
                                          "financial_year = '2026-27'"))).scalar_one()
        statement = (await conn.execute(text(
            "INSERT INTO statements (lab_member_id, billing_month, kind, invoice_no, financial_year, issued_on, "
            "due_on, plan, trial, price_list_version, supplier_name, supplier_gstin, supplier_state, supplier_address, "
            "recipient_name, recipient_gstin, recipient_state, place_of_supply, sac_code, taxable_paise, cgst_rate_bp, "
            "cgst_paise, sgst_rate_bp, sgst_paise, igst_rate_bp, igst_paise, total_paise, issued_by_actor_type, "
            "issued_by) VALUES (:l, :m, 'TAX_INVOICE', :no, '2026-27', current_date - 100, current_date - 85, "
            "'API', false, 1, 'N', '29AAACN1234Q1Z6', 'KA', 'A', 'R', '29ABCDE1234F1ZW', 'KA', 'KA', '998319', "
            "8474576271, 900, 762711864, 900, 762711865, 0, 0, 10000000000, 'CLI', 'ops:test') RETURNING id"),
            {"l": rich, "m": month, "no": f"NW/2627/{number:05d}"})).scalar_one()
        for n, item in enumerate(("PLAN_MONTHLY", "ORDER_COMPLETED", "ORDER_COMPLETED_NOT_BILLABLE",
                                  "REPORT_PUBLISHED_TO_ABHA", "API_ORDER_RECEIVED"), start=1):
            await conn.execute(text(
                "INSERT INTO statement_lines (statement_id, line_no, item, description, quantity, unit_paise, "
                "amount_paise) VALUES (:s, :n, CAST(:i AS billing_line_item), 'x', 1, :u, :u)"),
                {"s": statement, "n": n, "i": item, "u": 8474576271 if n == 1 else 0})
        credit_no = (await conn.execute(text("SELECT next_no - 1 FROM document_counters WHERE series = 'NWC' AND "
                                             "financial_year = '2026-27'"))).scalar_one()
        await conn.execute(text(
            "INSERT INTO credit_notes (credit_note_no, financial_year, lab_member_id, kind, against_statement_id, "
            "waiver_reason, place_of_supply, taxable_paise, cgst_rate_bp, cgst_paise, sgst_rate_bp, sgst_paise, "
            "igst_rate_bp, igst_paise, total_paise, issued_on, issued_by_actor_type, issued_by) VALUES (:no, "
            "'2026-27', :l, 'WAIVER', :s, 'GOODWILL', 'KA', 100, 0, 0, 0, 0, 0, 0, 100, current_date, 'CLI', "
            "'ops:test')"), {"l": rich, "s": statement, "no": f"NWC/2627/{credit_no:05d}"})
    await engine.dispose()
    paid = (await owner_conn.execute(text(
        "INSERT INTO payments (lab_member_id, kind, amount_paise, method, provider, provider_ref, received_on, "
        "recorded_by_actor_type, recorded_by) VALUES (:l, 'PAYMENT', 5000, 'UPI', 'manual', 'NEUTRAL-1', current_date, "
        "'CLI', 'ops:test') RETURNING id"), {"l": chosen[1]})).scalar_one()
    await owner_conn.execute(text(
        "INSERT INTO payments (lab_member_id, kind, amount_paise, method, provider, provider_ref, received_on, "
        "reverses_payment_id, reversal_reason, recorded_by_actor_type, recorded_by) VALUES (:l, 'REVERSAL', 5000, "
        "'UPI', 'manual', 'NEUTRAL-1', current_date, :p, 'BOUNCED', 'CLI', 'ops:test')"), {"l": chosen[1], "p": paid})
    await owner_conn.execute(text(
        "INSERT INTO billing_reminders (statement_id, kind, outcome) VALUES (:s, 'PAST_GRACE', 'NO_CONTACT')"),
        {"s": statement})


#: lab_test_offers: what may move a lab (review round 1, I-3). Everything else is varied in the related-rows test.
OFFER_POSITION_INPUTS = {"lab_member_id", "test_id", "price_paise", "withdrawn_at"}
OFFER_VARIED = {"id", "lab_code", "created_at", "updated_at"}


async def test_offer_columns_are_all_classified(owner_conn):
    columns = set((await owner_conn.execute(text(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' "
        "AND table_name = 'lab_test_offers'"))).scalars())
    assert columns == OFFER_POSITION_INPUTS | OFFER_VARIED


async def test_the_name_filter_keeps_the_relative_order(owner_conn):
    await load_seed()
    rng = random.Random(41)
    labs = await _generate(owner_conn, rng, 40)
    for i, lab_id in enumerate(labs):  # half the labs get a searchable word in their name
        if i % 2:
            await owner_conn.execute(text("UPDATE members SET legal_name = :n WHERE id = :id"),
                                     {"n": f"Sahyadri {i} – TEST ONLY", "id": lab_id})
    for sort in ("distance", "price"):
        full = await _order(sort)
        named = await _order(sort, name="sAhYaDrI")
        assert named == [lab for lab in full if labs.index(lab) % 2] and len(named) >= 10


async def test_order_by_uses_only_location_price_and_tiebreak():
    """Static check: every column the ORDER BY reads is a lab's location, its id (tie-break hash) or the price sum."""
    from sqlalchemy.sql import visitors

    from app.catalogue import lab_list as ll
    for sort in ("distance", "price"):
        q = ll.ListQuery(test_ids=(uuid.uuid4(),), codes=("CBC",), latitude=12.9, longitude=77.6, sort=sort,
                         radius_km=25.0, limit=20, offset=0)
        statement = ll.ordered_statement(q)
        columns = set()
        for clause in statement._order_by_clauses:
            for element in visitors.iterate(clause):
                table = getattr(element, "table", None)
                if table is not None and hasattr(element, "name"):
                    columns.add(f"{getattr(table, 'name', '?')}.{element.name}")
        assert columns == {"members.latitude", "members.longitude", "members.id", "offers.total_paise"}, columns


# ---------------------------------------------------------------- presence


async def test_ineligible_labs_are_absent(client, make_member_key, owner_conn, operator_key):
    from tests.catalogue_helpers import price, receivable_lab
    await load_seed()
    good = await receivable_lab(make_member_key, owner_conn, name="Good – TEST ONLY")
    defects = {
        "suspended": "UPDATE members SET suspended_at = now(), suspension_reason = 'COMPLAINT' WHERE id = :i",
        "not_accepting": "UPDATE members SET accepting_orders = false WHERE id = :i",
        "reverification": "UPDATE members SET reverification_required_at = now() WHERE id = :i",
        "unconfirmed_channel": "UPDATE members SET channel_confirmed_at = NULL WHERE id = :i",
        "pending": "UPDATE members SET verification_status = 'PENDING' WHERE id = :i",
        "rejected": "UPDATE members SET verification_status = 'REJECTED' WHERE id = :i",
        "no_location": "UPDATE members SET latitude = NULL, longitude = NULL WHERE id = :i",
        "outside_radius": "UPDATE members SET latitude = 18.94, longitude = 72.84 WHERE id = :i",
        "all_offers_withdrawn": "UPDATE lab_test_offers SET withdrawn_at = now() WHERE lab_member_id = :i",
        "one_offer_withdrawn": "UPDATE lab_test_offers SET withdrawn_at = now() WHERE lab_member_id = :i AND "
                               "test_id = (SELECT id FROM catalogue_tests WHERE code = 'LIPID')",
        "missing_one_test": "UPDATE lab_test_offers SET test_id = (SELECT id FROM catalogue_tests WHERE code = 'TSH') "
                            "WHERE lab_member_id = :i AND test_id = (SELECT id FROM catalogue_tests WHERE code = "
                            "'LIPID')",
    }
    labs = {}
    for name in ["good", *defects]:
        lab = good if name == "good" else await receivable_lab(make_member_key, owner_conn, name=f"{name} – TEST ONLY")
        for code in CODES:
            await price(client, lab, code, 10_000)
        labs[name] = lab
    for name, sql in defects.items():
        await owner_conn.execute(text(sql), {"i": labs[name].member_id})
    present = set(await _order("distance")) | set(await _order("price"))
    assert present == {labs["good"].member_id}
