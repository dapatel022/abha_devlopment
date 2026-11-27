"""Plan 05 task 2: family orders — shape, keying, consent, the app's own lab choice.

- P5-9: evidence kind APP_RECORDED_PATIENT_CHOICE in the enum AND in ``ck_order_sends_choice`` (carry-forward: one
  migration). The enum value is added in its own committed step (PostgreSQL refuses a new enum value in the
  transaction that added it).
- P5-4 / P5-7: the family facts on ``orders`` (account ref, relationship, minor, consent basis/time/text version), set
  at creation and never changed (trigger ``trg_orders_family_facts_frozen``).
- P5-6: ``patients.family_account_ref`` and a stored generated ``patient_scope`` on both tables (the clinic, or
  ``acct:<account ref>``). ``fk_orders_patient_owner`` becomes (patient, sender, scope) → patients: a clinic-less order
  can never point at a clinic's record or at another account's record (closes the MATCH SIMPLE gap, 04A round 3).
- P5-3: ``ck_orders_family_shape`` — a family order is exactly an APP order without a clinic, carries every family fact,
  no clinical note, urgency ROUTINE; a minor ⇔ a parent's/guardian's consent; basis SELF ⇔ relationship SELF.

Before altering: clinic-less patients or orders could only have been written directly by tests (the service refused
family orders until now). If any exist, the migration stops and says to reset the dev volume.

Revision ID: 0043_family_orders
Revises: 0042_family_catalogue
"""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0043_family_orders"
down_revision = "0042_family_catalogue"
branch_labels = None
depends_on = None

SCOPE = "COALESCE(clinic_member_id::text, 'acct:' || family_account_ref)"
RELATIONSHIPS = ("SELF", "CHILD", "PARENT", "SPOUSE", "SIBLING", "GRANDPARENT", "GRANDCHILD", "OTHER_FAMILY")
BASES = ("SELF", "PARENT_OR_GUARDIAN_OF_MINOR", "ADULT_PATIENT_AGREED", "LAWFUL_GUARDIAN_OF_ADULT")

#: FROZEN copies (a migration never imports code that may change later). NEW = states.choice_check_sql() of plan 05.
_COMMON = ("(choice_mode = 'ASK_PATIENT' AND chosen_by = 'PATIENT' AND evidence = 'PATIENT_LINK_OTP') OR "
           "(choice_mode = 'DOCTOR_PRESELECTED' AND chosen_by = 'DOCTOR_WITH_PATIENT_AGREEMENT' AND evidence = "
           "'CLINIC_RECORDED_PATIENT_AGREEMENT') OR (choice_mode = 'DOCTOR_PRESELECTED' AND chosen_by = "
           "'DOCTOR_WITH_PATIENT_AGREEMENT' AND evidence = 'PATIENT_LINK_OTP') OR (choice_mode = 'DOCTOR_PRESELECTED' "
           "AND chosen_by = 'PATIENT' AND evidence = 'PATIENT_LINK_OTP') OR (choice_mode = 'PATIENT_CHOSE_IN_CLINIC' AND "
           "chosen_by = 'PATIENT' AND evidence = 'CLINIC_RECORDED_PATIENT_CHOICE') OR (choice_mode = "
           "'PATIENT_CODE_AT_LAB' AND chosen_by = 'PATIENT_AT_LAB_WITH_CODE' AND evidence = 'LAB_CODE_OTP')")
_REF = " AND ((evidence IN ('PATIENT_LINK_OTP', 'LAB_CODE_OTP')) = (evidence_ref IS NOT NULL))"
NEW_CHOICES = ("((choice_mode = 'ASK_PATIENT' AND chosen_by = 'PATIENT' AND evidence = 'APP_RECORDED_PATIENT_CHOICE') "
               f"OR {_COMMON}){_REF}")
OLD_CHOICES = f"({_COMMON}){_REF}"

FAMILY_SHAPE = (
    "((sender_kind = 'APP' AND clinic_member_id IS NULL) = (family_account_ref IS NOT NULL)) "
    "AND (family_account_ref IS NULL) = (family_relationship IS NULL) "
    "AND (family_account_ref IS NULL) = (patient_is_minor IS NULL) "
    "AND (family_account_ref IS NULL) = (consent_basis IS NULL) "
    "AND (family_account_ref IS NULL) = (consent_recorded_at IS NULL) "
    "AND (family_account_ref IS NULL) = (consent_text_version IS NULL) "
    "AND (family_account_ref IS NULL OR (urgency = 'ROUTINE' AND clinical_note IS NULL "
    "AND patient_is_minor = (consent_basis = 'PARENT_OR_GUARDIAN_OF_MINOR') "
    "AND (consent_basis = 'SELF') = (family_relationship = 'SELF')))"
)

FROZEN = """
    CREATE FUNCTION orders_family_facts_frozen() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.family_account_ref IS DISTINCT FROM OLD.family_account_ref
                OR NEW.family_relationship IS DISTINCT FROM OLD.family_relationship
                OR NEW.patient_is_minor IS DISTINCT FROM OLD.patient_is_minor
                OR NEW.consent_basis IS DISTINCT FROM OLD.consent_basis
                OR NEW.consent_recorded_at IS DISTINCT FROM OLD.consent_recorded_at
                OR NEW.consent_text_version IS DISTINCT FROM OLD.consent_text_version THEN
            RAISE EXCEPTION 'the family facts of an order never change' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""


def _scope_column() -> sa.Column:
    return sa.Column("patient_scope", sa.Text(), sa.Computed(SCOPE, persisted=True), nullable=False)


def upgrade() -> None:
    bind = op.get_bind()
    clinic_less = bind.execute(sa.text(
        "SELECT (SELECT count(*) FROM patients WHERE clinic_member_id IS NULL) "
        "+ (SELECT count(*) FROM orders WHERE clinic_member_id IS NULL)")).scalar_one()
    if clinic_less:
        raise RuntimeError(f"{clinic_less} clinic-less patient/order rows exist (only tests ever wrote them directly); "
                           "reset the dev volume before upgrading to family orders")
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE order_choice_evidence ADD VALUE IF NOT EXISTS 'APP_RECORDED_PATIENT_CHOICE'")
    postgresql.ENUM(*RELATIONSHIPS, name="order_family_relationship").create(bind)
    postgresql.ENUM(*BASES, name="order_consent_basis").create(bind)

    op.add_column("patients", sa.Column("family_account_ref", sa.String(64), nullable=True))
    op.add_column("patients", _scope_column())
    op.create_check_constraint("ck_patients_scope_source", "patients",
                               "(clinic_member_id IS NULL) <> (family_account_ref IS NULL)")

    op.add_column("orders", sa.Column("family_account_ref", sa.String(64), nullable=True))
    op.add_column("orders", sa.Column("family_relationship", postgresql.ENUM(
        name="order_family_relationship", create_type=False), nullable=True))
    op.add_column("orders", sa.Column("patient_is_minor", sa.Boolean(), nullable=True))
    op.add_column("orders", sa.Column("consent_basis", postgresql.ENUM(name="order_consent_basis", create_type=False),
                                      nullable=True))
    op.add_column("orders", sa.Column("consent_recorded_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("orders", sa.Column("consent_text_version", sa.String(32), nullable=True))
    op.add_column("orders", _scope_column())

    op.drop_constraint("fk_orders_patient_owner", "orders", type_="foreignkey")
    op.drop_constraint("uq_patients_id_owner_clinic", "patients", type_="unique")
    op.create_unique_constraint("uq_patients_id_owner_scope", "patients", ["id", "owner_member_id", "patient_scope"])
    op.execute("ALTER TABLE orders ADD CONSTRAINT fk_orders_patient_owner FOREIGN KEY (patient_id, sender_member_id, "
               "patient_scope) REFERENCES patients (id, owner_member_id, patient_scope) ON DELETE RESTRICT")
    op.drop_index("uq_patients_owner_clinic_ref", "patients")
    op.create_index("uq_patients_owner_clinic_ref", "patients", ["owner_member_id", "patient_scope", "sender_ref"],
                    unique=True, postgresql_where=sa.text("sender_ref IS NOT NULL"))
    op.create_check_constraint("ck_orders_family_shape", "orders", FAMILY_SHAPE)
    op.execute(FROZEN)
    op.execute("CREATE TRIGGER trg_orders_family_facts_frozen BEFORE UPDATE ON orders FOR EACH ROW "
               "EXECUTE FUNCTION orders_family_facts_frozen()")

    op.drop_constraint("ck_order_sends_choice", "order_sends", type_="check")
    op.create_check_constraint("ck_order_sends_choice", "order_sends", NEW_CHOICES)


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    # Review round 1 (data M-7): the old shape cannot hold a family order (no clinic, no doctor) nor a send chosen in a
    # family app — say so plainly instead of failing half-way on a CHECK.
    family = op.get_bind().execute(sa.text(
        "SELECT (SELECT count(*) FROM orders WHERE clinic_member_id IS NULL) + (SELECT count(*) FROM order_sends WHERE "
        "evidence = 'APP_RECORDED_PATIENT_CHOICE') + (SELECT count(*) FROM patients WHERE clinic_member_id IS NULL)"
    )).scalar_one()
    if family:
        raise RuntimeError(f"{family} family orders, family patients or sends chosen in a family app exist; the schema "
                           "below 0043 cannot hold them. Reset the dev volume to go below 0043.")
    op.drop_constraint("ck_order_sends_choice", "order_sends", type_="check")
    op.create_check_constraint("ck_order_sends_choice", "order_sends", OLD_CHOICES)
    op.execute("DROP TRIGGER trg_orders_family_facts_frozen ON orders")
    op.execute("DROP FUNCTION orders_family_facts_frozen()")
    op.drop_constraint("ck_orders_family_shape", "orders", type_="check")
    op.drop_index("uq_patients_owner_clinic_ref", "patients")
    op.drop_constraint("fk_orders_patient_owner", "orders", type_="foreignkey")
    op.drop_constraint("uq_patients_id_owner_scope", "patients", type_="unique")
    for column in ("patient_scope", "consent_text_version", "consent_recorded_at", "consent_basis", "patient_is_minor",
                   "family_relationship", "family_account_ref"):
        op.drop_column("orders", column)
    op.drop_constraint("ck_patients_scope_source", "patients", type_="check")
    op.drop_column("patients", "patient_scope")
    op.drop_column("patients", "family_account_ref")
    op.create_unique_constraint("uq_patients_id_owner_clinic", "patients", ["id", "owner_member_id",
                                                                            "clinic_member_id"])
    op.execute("ALTER TABLE orders ADD CONSTRAINT fk_orders_patient_owner FOREIGN KEY (patient_id, sender_member_id, "
               "clinic_member_id) REFERENCES patients (id, owner_member_id, clinic_member_id) ON DELETE RESTRICT")
    op.create_index("uq_patients_owner_clinic_ref", "patients", ["owner_member_id", "clinic_member_id", "sender_ref"],
                    unique=True, postgresql_where=sa.text("sender_ref IS NOT NULL"),
                    postgresql_nulls_not_distinct=True)
    op.execute("DROP TYPE order_consent_basis")
    op.execute("DROP TYPE order_family_relationship")
    # The enum value APP_RECORDED_PATIENT_CHOICE stays (PostgreSQL cannot drop one); nothing may use it any more.
