"""Plan 05 review round 1, found by the live check: "every patient text names its sender" applies to NEW texts only.

0047 added ``ck_outgoing_messages_patient_sender`` NOT VALID — but PostgreSQL enforces a NOT VALID check on every UPDATE
too, so the worker could no longer redact (or deliver) a patient text written before 0047 (no sender): the redaction
sweep failed every time on the dev database. The rule moves to a BEFORE INSERT trigger: a new patient order/result text
without its sender is refused; older rows may still be delivered and redacted.

Revision ID: 0048_new_texts_name_sender
Revises: 0047_family_round1
"""
from alembic import op

revision = "0048_new_texts_name_sender"
down_revision = "0047_family_round1"
branch_labels = None
depends_on = None

#: FROZEN copy of messaging.ceiling.PATIENT_TEMPLATES at this migration (tests/test_plan05_round1.py compares).
PATIENT_TEMPLATES = ("CRITICAL_RESULT_PATIENT", "ORDER_CANCELLED", "ORDER_CHOOSE_AGAIN", "ORDER_CODE", "ORDER_EXPIRED",
                     "ORDER_LINK", "ORDER_PAUSED", "ORDER_RECOLLECTION", "ORDER_REMINDER", "ORDER_SENT",
                     "ORDER_STALLED", "PHONE_DAILY_SUMMARY", "RESULT_CORRECTED", "RESULT_NOT_PERFORMED",
                     "RESULT_OVERDUE", "RESULT_READY", "RESULT_UPDATED", "RESULT_WITHDRAWN")
_LIST = ", ".join(f"'{t}'" for t in PATIENT_TEMPLATES)

TRIGGER = f"""
    CREATE FUNCTION outgoing_messages_patient_sender() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.sender_member_id IS NULL AND NEW.template::text IN ({_LIST}) THEN
            RAISE EXCEPTION 'a patient order/result text names the sender whose order caused it'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""


def upgrade() -> None:
    op.drop_constraint("ck_outgoing_messages_patient_sender", "outgoing_messages", type_="check")
    op.execute(TRIGGER)
    op.execute("CREATE TRIGGER trg_outgoing_messages_patient_sender BEFORE INSERT ON outgoing_messages FOR EACH ROW "
               "EXECUTE FUNCTION outgoing_messages_patient_sender()")


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_outgoing_messages_patient_sender ON outgoing_messages")
    op.execute("DROP FUNCTION outgoing_messages_patient_sender()")
    op.execute(f"ALTER TABLE outgoing_messages ADD CONSTRAINT ck_outgoing_messages_patient_sender CHECK "
               f"(sender_member_id IS NOT NULL OR template::text NOT IN ({_LIST})) NOT VALID")
