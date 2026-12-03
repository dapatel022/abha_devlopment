"""Plan WEB task B1a (O-5, ruling W-3): a link the PATIENT asked for ("Text me a new link").

- ``message_template`` gains ``PATIENT_NEW_LINK`` (its own essential text; added in its own transaction, as 0043).
- ``patient_links.requested_by_patient`` (default false): such links count against their own per-order limits and never
  use up the clinic's resends or the lab's automatic result texts. A link is asked for by the patient OR by the clinic,
  never both (a CHECK created VALID — DONT-DO #65: every existing row has both false).
- The redaction rule (``outgoing_messages_legal``): the new text holds a live link, so its delivered body may be
  blanked — 0051's function with the list extended (loaded from 0061 so the two cannot differ in anything else).
- The "every patient text names its sender" rule (``outgoing_messages_patient_sender``, 0048): the new text is a
  patient text (``messaging.ceiling.PATIENT_TEMPLATES``), so it must name the sender whose order caused it.

Downgrade: refused BEFORE its first step while a self-requested link or a PATIENT_NEW_LINK text exists
(``app.migration_guard.DOWNGRADE_REFUSALS``, DONT-DO #72); the enum value stays (PostgreSQL cannot drop one).

Revision ID: 0076_patient_self_links
Revises: 0075_abdm_r3
"""
import importlib.util
import pathlib

import sqlalchemy as sa

from alembic import op

revision = "0076_patient_self_links"
down_revision = "0075_abdm_r3"
branch_labels = None
depends_on = None

SEARCH_PATH = "SET search_path = pg_catalog, public, pg_temp"
NEW_TEMPLATE = "PATIENT_NEW_LINK"


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, pathlib.Path(__file__).with_name(file))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


V48 = _load("migration_0048", "0048_new_texts_name_sender.py")
V61 = _load("migration_0061", "0061_abdm_link_otp_secret.py")

#: The redaction rule as 0061 left it, and with the new text added.
OUTGOING_LEGAL_0061 = V61.V51.OUTGOING_LEGAL.replace(V61.OLD_LIST, V61.NEW_LIST)
SECRET_LIST = ", ".join(f"'{t}'" for t in sorted((*V61.V51.SECRET, "ABDM_LINK_OTP", NEW_TEMPLATE)))
assert V61.NEW_LIST in OUTGOING_LEGAL_0061
OUTGOING_LEGAL = OUTGOING_LEGAL_0061.replace(V61.NEW_LIST, SECRET_LIST)

#: FROZEN copy of messaging.ceiling.PATIENT_TEMPLATES at this migration (tests/test_plan05_round1.py compares the
#: latest migration's list with the code's).
PATIENT_TEMPLATES = tuple(sorted((*V48.PATIENT_TEMPLATES, NEW_TEMPLATE)))
_SENDER_LIST = ", ".join(f"'{t}'" for t in PATIENT_TEMPLATES)


def sender_trigger(listed: str) -> str:
    """0048's function with ``listed`` and the fixed search_path 0051 gave it (a CREATE OR REPLACE resets it)."""
    return f"""
    CREATE OR REPLACE FUNCTION public.outgoing_messages_patient_sender() RETURNS trigger LANGUAGE plpgsql {SEARCH_PATH}
    AS $$
    BEGIN
        IF NEW.sender_member_id IS NULL AND NEW.template::text IN ({listed}) THEN
            RAISE EXCEPTION 'a patient order/result text names the sender whose order caused it'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"ALTER TYPE message_template ADD VALUE IF NOT EXISTS '{NEW_TEMPLATE}'")
    op.add_column("patient_links", sa.Column("requested_by_patient", sa.Boolean(), nullable=False,
                                             server_default=sa.text("false")))
    op.create_check_constraint("ck_patient_links_one_requester", "patient_links",
                               "NOT (requested_by_patient AND requested_by_clinic)")
    op.execute(OUTGOING_LEGAL)
    op.execute(sender_trigger(_SENDER_LIST))


def downgrade() -> None:
    from app.migration_guard import refuse_destructive_downgrade

    refuse_destructive_downgrade()
    # Backstop: the data check runs in alembic/env.py BEFORE the first step (DONT-DO #72).
    bind = op.get_bind()
    held = bind.exec_driver_sql(
        "SELECT (SELECT count(*) FROM patient_links WHERE requested_by_patient) + (SELECT count(*) FROM "
        f"outgoing_messages WHERE template::text = '{NEW_TEMPLATE}')").scalar()
    if held:
        raise RuntimeError("patients asked for new links; below 0076 they would count against the clinic's resends")
    op.execute(sender_trigger(", ".join(f"'{t}'" for t in V48.PATIENT_TEMPLATES)))
    op.execute(OUTGOING_LEGAL_0061)
    op.drop_constraint("ck_patient_links_one_requester", "patient_links", type_="check")
    op.drop_column("patient_links", "requested_by_patient")
