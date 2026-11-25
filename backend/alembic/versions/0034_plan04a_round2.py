"""Plan 04A review round 2.

- Poisoned timers retried on a backoff (``orders.timer_failed_at``) and flagged (attention TIMER_FAILED).
- A lab's release note has its own column (``order_sends.release_note``); every recollection keeps its reason and note
  on its own event (``order_events.recollection_reason``, ``order_events.note``).
- ``members.doctors_see_all_clinic_orders`` (a clinic setting, default off; coordinator ruling R2-6).
- Message template ORDER_PAUSED ("contact your clinic" while the sender cannot send).
- Repair of old rows that 0033 left (dev data only, but migrations must be right): an app's ONE patient record that
  orders of two clinics pointed at becomes one record per clinic (the copy takes the order's own snapshot, never the
  ABHA number — the person at the other clinic may be someone else); orders get the ABHA snapshot of their (repaired)
  record when they had none. Then the database guarantees an order's patient belongs to its sender and clinic
  (``fk_orders_patient_owner``).

Revision ID: 0034_plan04a_round2
Revises: 0033_plan04a_round1
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0034_plan04a_round2"
down_revision = "0033_plan04a_round1"
branch_labels = None
depends_on = None

recollection_reason = postgresql.ENUM(name="order_recollection_reason", create_type=False)

_MISMATCH = ("(p.owner_member_id <> o.sender_member_id "
             "OR p.clinic_member_id IS DISTINCT FROM o.clinic_member_id)")

#: Run in order on one connection (the test runs them too).
REPAIR = (
    # 1. point an order at the sender's record for ITS clinic with the same reference, if one exists
    "UPDATE orders o SET patient_id = q.id FROM patients p, patients q "
    f"WHERE p.id = o.patient_id AND {_MISMATCH} AND p.sender_ref IS NOT NULL "
    "AND q.owner_member_id = o.sender_member_id AND q.clinic_member_id IS NOT DISTINCT FROM o.clinic_member_id "
    "AND q.sender_ref = p.sender_ref",
    # 2. otherwise give it a new record of its own (one per sender, clinic and old record), from the order's snapshot
    "CREATE TEMP TABLE patient_repair AS SELECT d.*, gen_random_uuid() AS new_id FROM ("
    "SELECT DISTINCT ON (o.sender_member_id, o.clinic_member_id, o.patient_id) o.sender_member_id, "
    "o.clinic_member_id, o.patient_id, p.sender_ref, o.patient_name, o.patient_birth_date, o.patient_age_years, "
    "o.patient_age_recorded_at, o.patient_sex FROM orders o JOIN patients p ON p.id = o.patient_id "
    f"WHERE {_MISMATCH} ORDER BY o.sender_member_id, o.clinic_member_id, o.patient_id, o.created_at) d",
    "INSERT INTO patients (id, owner_member_id, clinic_member_id, sender_ref, full_name, birth_date, age_years, "
    "age_recorded_at, sex) SELECT new_id, sender_member_id, clinic_member_id, sender_ref, patient_name, "
    "patient_birth_date, patient_age_years, patient_age_recorded_at, patient_sex FROM patient_repair",
    "UPDATE orders o SET patient_id = r.new_id FROM patient_repair r WHERE o.patient_id = r.patient_id "
    "AND o.sender_member_id = r.sender_member_id AND o.clinic_member_id IS NOT DISTINCT FROM r.clinic_member_id",
    "DROP TABLE patient_repair",
    # 3. an order without an ABHA snapshot takes its record's (same keys only)
    "UPDATE orders o SET abha_digest = p.abha_digest, abha_encrypted = p.abha_encrypted, abha_mask = p.abha_mask, "
    "abha_checksum_valid = p.abha_checksum_valid FROM patients p WHERE p.id = o.patient_id "
    "AND o.abha_digest IS NULL AND p.abha_digest IS NOT NULL AND p.hmac_key_fp = o.hmac_key_fp "
    "AND p.enc_key_fp = o.enc_key_fp",
)

ADD_PATIENT_FK = (
    "ALTER TABLE orders ADD CONSTRAINT fk_orders_patient_owner FOREIGN KEY (patient_id, sender_member_id, "
    "clinic_member_id) REFERENCES patients (id, owner_member_id, clinic_member_id) ON DELETE RESTRICT"
)


def upgrade() -> None:
    op.execute("ALTER TYPE order_attention ADD VALUE IF NOT EXISTS 'TIMER_FAILED'")
    op.execute("ALTER TYPE message_template ADD VALUE IF NOT EXISTS 'ORDER_PAUSED'")
    op.add_column("orders", sa.Column("timer_failed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("order_sends", sa.Column("release_note", sa.String(500), nullable=True))
    op.add_column("order_events", sa.Column("recollection_reason", recollection_reason, nullable=True))
    op.add_column("order_events", sa.Column("note", sa.String(500), nullable=True))
    op.add_column("members", sa.Column("doctors_see_all_clinic_orders", sa.Boolean(), nullable=False,
                                       server_default=sa.false()))
    # The repair inserts patient rows: the owner role bypasses nothing here (no triggers on patients).
    for sql in REPAIR:
        op.execute(sql)
    op.create_unique_constraint("uq_patients_id_owner_clinic", "patients", ["id", "owner_member_id", "clinic_member_id"])
    op.execute(ADD_PATIENT_FK)


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
