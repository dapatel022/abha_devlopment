"""Plan 06 review round 1 — whose "yes", and one lab per HFR id.

- ``ck_abha_agreements_evidence`` (P-3): the CLINIC channel — a clinic or its EHR sent "agree" with an M1 code —
  carries only the verification (which itself names who acted: the key or the dashboard session).
- ``uq_members_lab_hfr_id`` (P-5, NB-031; owner Q-2): ONE approved LAB per HFR id. Existing duplicates (the dev
  database holds dozens of live-check labs on two HFR ids) are RESOLVED, not refused (ledger Ruling R1-27): per HFR id
  the earliest-approved lab keeps it (verified_at, then created_at, then id); every later one gives it up (hfr_id NULL)
  with an audit row ``member.hfr_id_released`` (actor SYSTEM, ``migration:0065``) — the operator sees it and the lab
  shows NO_HFR_ID in its readiness. Review round 2 (Q-6): that release happens in local/test ONLY; anywhere else (or
  with ``-x hfr_duplicates=refuse``) the migration REFUSES and lists the labs for the operator. A held change (pending_changes) is untouched; its approval is refused while the
  id is in use (409 HFR_ID_IN_USE).

Revision ID: 0065_abdm_r1_publish
Revises: 0064_abdm_r1_callbacks
"""
import json

import sqlalchemy as sa

from alembic import op

revision = "0065_abdm_r1_publish"
down_revision = "0064_abdm_r1_callbacks"
branch_labels = None
depends_on = None

OLD_EVIDENCE = (
    "CASE channel::text "
    "WHEN 'ORDER_PHONE_LINK' THEN num_nonnulls(patient_link_id, patient_session_id) = 2 "
    "AND num_nonnulls(api_key_id, declared_actor, abha_verification_id, callback_id) = 0 "
    "WHEN 'FAMILY_APP' THEN num_nonnulls(api_key_id, declared_actor) = 2 "
    "AND num_nonnulls(patient_link_id, patient_session_id, abha_verification_id, callback_id) = 0 "
    "WHEN 'ABHA_HOLDER_OTP' THEN abha_verification_id IS NOT NULL "
    "AND num_nonnulls(patient_link_id, patient_session_id, api_key_id, declared_actor, callback_id) = 0 "
    "WHEN 'ABDM_PHR_LINK' THEN callback_id IS NOT NULL "
    "AND num_nonnulls(patient_link_id, patient_session_id, api_key_id, declared_actor, abha_verification_id) = 0 "
    "ELSE false END")
NEW_EVIDENCE = OLD_EVIDENCE.replace(
    "ELSE false END",
    "WHEN 'CLINIC' THEN abha_verification_id IS NOT NULL "
    "AND num_nonnulls(patient_link_id, patient_session_id, api_key_id, declared_actor, callback_id) = 0 "
    "ELSE false END")

DUPLICATES_SQL = """
    SELECT id, hfr_id, keeper FROM (
        SELECT id, hfr_id, first_value(id) OVER w AS keeper, row_number() OVER w AS n
        FROM members WHERE kind = 'LAB' AND verification_status = 'APPROVED' AND hfr_id IS NOT NULL
        WINDOW w AS (PARTITION BY hfr_id ORDER BY verified_at NULLS LAST, created_at, id)) x
    WHERE n > 1 ORDER BY hfr_id, id"""


def upgrade() -> None:
    op.drop_constraint("ck_abha_agreements_evidence", "abha_agreements", type_="check")
    op.create_check_constraint("ck_abha_agreements_evidence", "abha_agreements", NEW_EVIDENCE)
    bind = op.get_bind()
    released = bind.execute(sa.text(DUPLICATES_SQL)).all()
    if released and _refuse_duplicates():
        # Review round 2 (Q-6; spec Q-5, data Q-1): outside local/test a real lab's HFR id is NEVER released silently
        # — the migration refuses and lists the labs; the operator gives each lab its own id (or removes the wrong
        # one), then runs it again.
        listed = "; ".join(f"HFR id {hfr}: lab {member} (kept by the earlier lab {keeper})"
                           for member, hfr, keeper in released)
        raise RuntimeError(f"0065: {len(released)} approved labs share an HFR id with an earlier lab — resolve them "
                           f"before upgrading: {listed}")
    for member_id, _hfr, keeper in released:
        bind.execute(sa.text("UPDATE members SET hfr_id = NULL WHERE id = :m"), {"m": member_id})
        bind.execute(sa.text(
            "INSERT INTO audit_events (actor_key_id, actor_type, actor_user_id, action, subject_type, subject_id, "
            "member_id, detail) VALUES (NULL, 'SYSTEM', 'migration:0065', 'member.hfr_id_released', 'member', "
            ":s, :m, CAST(:d AS jsonb))"),
            {"s": str(member_id), "m": member_id,
             "d": json.dumps({"reason": "ONE_APPROVED_LAB_PER_HFR_ID", "kept_by_member_id": str(keeper)})})
    if released:
        print(f"0065: {len(released)} approved labs shared an HFR id with an earlier lab; their HFR id was released "
              "(audited as member.hfr_id_released)")
    op.create_index("uq_members_lab_hfr_id", "members", ["hfr_id"], unique=True,
                    postgresql_where=sa.text("kind = 'LAB' AND verification_status = 'APPROVED' AND hfr_id IS NOT NULL"))


def _refuse_duplicates() -> bool:
    """Review round 2 (Q-6): refuse outside local/test (ENVIRONMENT, read as alembic/env.py reads it), or when asked:
    ``alembic -x hfr_duplicates=refuse upgrade head``."""
    from alembic import context

    from app.migration_guard import migration_environment
    asked = context.get_x_argument(as_dictionary=True).get("hfr_duplicates")
    return asked == "refuse" or migration_environment() not in ("local", "test")


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    op.drop_index("uq_members_lab_hfr_id", "members")
    op.drop_constraint("ck_abha_agreements_evidence", "abha_agreements", type_="check")
    op.create_check_constraint("ck_abha_agreements_evidence", "abha_agreements", OLD_EVIDENCE)
    # The released HFR ids are not restored (the audit rows say which lab held which).
